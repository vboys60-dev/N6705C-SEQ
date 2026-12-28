"""Discovery merges backends and contains backend hangs/crashes."""

import multiprocessing as mp
import os
import sys
import time
from types import SimpleNamespace

import pytest

from n6705c.core import transport


def test_usb_key_normalizes_backend_spellings():
    hex_resource = "USB0::0x0957::0x8C18::MY51141600::INSTR"
    decimal_resource = "usb1::2391::35864::my51141600::0::INSTR"
    assert transport._usb_key(hex_resource) == (2391, 35864, "MY51141600")
    assert transport._usb_key(hex_resource) == transport._usb_key(decimal_resource)
    assert transport._usb_key(hex_resource) != transport._usb_key(
        hex_resource.replace("MY51141600", "MY51141601")
    )


@pytest.mark.parametrize("resource", [
    "TCPIP0::2391::35864::MY51141600::INSTR",
    "ASRL1::INSTR", "", "USB0::2391", "USB0::bad::35864::serial",
    "USB0::2391::bad::serial",
])
def test_usb_key_ignores_non_usb_and_malformed_resources(resource):
    assert transport._usb_key(resource) is None


def test_list_on_merges_usb_backend_spellings(monkeypatch):
    hex_resource = "USB0::0x0957::0x8C18::MY51141600::INSTR"
    decimal_resource = "USB0::2391::35864::MY51141600::0::INSTR"
    second = "USB0::2391::35864::MY51141601::0::INSTR"

    def manager(candidate):
        return SimpleNamespace(list_resources=lambda: {
            "": [hex_resource], "@py": [decimal_resource, second],
        }[candidate])

    monkeypatch.setitem(sys.modules, "pyvisa", SimpleNamespace(ResourceManager=manager))
    monkeypatch.setattr(transport, "_register_libusb", lambda: None)
    assert transport._list_on(["", "@py"]) == [hex_resource, second]


@pytest.mark.parametrize("close_fails", [False, True])
def test_visa_open_failure_falls_back_without_closing_shared_manager(monkeypatch, close_fails):
    events = []
    inst = SimpleNamespace()

    class Manager:
        def __init__(self, candidate):
            self.candidate = candidate
            events.append(("manager", candidate))

        def open_resource(self, resource):
            assert resource == "USB1"
            events.append(("open", self.candidate))
            if self.candidate == "":
                raise OSError("injected open failure")
            return inst

        def close(self):
            events.append(("close", self.candidate))
            if close_fails:
                raise RuntimeError("injected close failure")

    monkeypatch.setitem(sys.modules, "pyvisa", SimpleNamespace(ResourceManager=Manager))
    monkeypatch.setattr(transport, "_candidates", lambda backend: ["", "@py"])
    monkeypatch.setattr(transport, "_register_libusb", lambda: None)

    result = transport.VisaTransport("USB1")

    assert result._inst is inst
    assert result._backend_used == "@py"
    assert events == [
        ("manager", ""), ("open", ""),
        ("manager", "@py"), ("open", "@py"),
    ]


@pytest.mark.parametrize("close_fails", [False, True])
def test_visa_timeout_failure_closes_instrument_only(monkeypatch, close_fails):
    closed = []
    failure = ValueError("injected timeout failure")

    class Instrument:
        @property
        def timeout(self):
            return 0

        @timeout.setter
        def timeout(self, value):
            raise failure

        def close(self):
            closed.append("inst")
            if close_fails:
                raise RuntimeError("instrument close failed")

    class Manager:
        def open_resource(self, resource):
            return Instrument()

        def close(self):
            closed.append("rm")
            if close_fails:
                raise RuntimeError("manager close failed")

    monkeypatch.setitem(sys.modules, "pyvisa", SimpleNamespace(ResourceManager=lambda backend: Manager()))

    with pytest.raises(ValueError) as caught:
        transport.VisaTransport("USB1", backend="test")

    assert caught.value is failure
    assert closed == ["inst"]


def _success(conn, candidates):
    conn.send(candidates)
    conn.close()


def _hang(conn, candidates):
    time.sleep(60)


def _crash(conn, candidates):
    os._exit(7)


def _no_answer(conn, candidates):
    conn.close()


@pytest.mark.parametrize("entrypoint", ["list_resources", "_list_on"])
def test_list_resources_merges_skips_without_closing_shared_manager(monkeypatch, entrypoint):
    opened, closed, registered = [], [], []

    class Manager:
        def __init__(self, candidate):
            opened.append(candidate)
            self.candidate = candidate
            if candidate == "missing":
                raise OSError("not installed")

        def list_resources(self):
            if self.candidate == "broken":
                raise OSError("discovery failed")
            return {"": ["ASRL1", "USB1", "USB1"], "@py": ["USB1", "TCPIP1"]}[self.candidate]

        def close(self):
            closed.append(self.candidate)

    monkeypatch.setitem(sys.modules, "pyvisa", SimpleNamespace(ResourceManager=Manager))
    candidates = ["", "missing", "broken", "@py"]
    monkeypatch.setattr(transport, "_candidates", lambda backend: candidates)
    monkeypatch.setattr(transport, "_register_libusb", lambda: registered.append(True))
    if entrypoint == "list_resources":
        result = transport.list_resources()
    else:
        result = transport._list_on(candidates)
    assert result == ["ASRL1", "USB1", "TCPIP1"]
    assert opened == ["", "missing", "broken", "@py"]
    assert closed == []
    assert registered == [True]


@pytest.mark.parametrize("entrypoint", ["list_resources", "_list_on"])
def test_list_resources_failure_does_not_close_shared_manager(monkeypatch, entrypoint):
    listed, closed = [], []

    class Manager:
        def list_resources(self):
            listed.append(True)
            raise OSError("discovery failed")

        def close(self):
            closed.append(True)

    manager = Manager()
    monkeypatch.setitem(sys.modules, "pyvisa", SimpleNamespace(ResourceManager=lambda backend: manager))
    monkeypatch.setattr(transport, "_candidates", lambda backend: ["test"])

    if entrypoint == "list_resources":
        result = transport.list_resources()
    else:
        result = transport._list_on(["test"])

    assert result == []
    assert listed == [True]
    assert closed == []


def test_scan_candidates_computed_in_parent(monkeypatch):
    calls = []

    def candidates(backend):
        assert not mp.current_process().daemon
        calls.append(backend)
        return ["", "@py"]

    monkeypatch.setattr(transport, "_candidates", candidates)
    assert transport.scan_resources(5, _target=_success) == [("", ""), ("@py", "")]
    assert calls == ["auto"]


@pytest.mark.parametrize("target,match", [(_hang, "timed out"), (_crash, "crashed"), (_no_answer, "crashed")])
def test_scan_contains_hang_and_crash(monkeypatch, target, match):
    monkeypatch.setattr(transport, "_candidates", lambda backend: ["@py"])
    before = {p.pid for p in mp.active_children()}
    start = time.monotonic()
    with pytest.raises(transport.TransportError, match=match):
        transport.scan_resources(1, _target=target)
    assert time.monotonic() - start < 4
    assert {p.pid for p in mp.active_children()} == before


def test_scan_poll_broken_pipe_is_crash(monkeypatch):
    pipe = mp.Pipe

    def broken_poll(timeout):
        raise BrokenPipeError("child pipe closed")

    def broken_pipe(*args, **kwargs):
        parent_conn, child_conn = pipe(*args, **kwargs)
        return SimpleNamespace(poll=broken_poll, recv=parent_conn.recv, close=parent_conn.close), child_conn

    monkeypatch.setattr(transport, "_candidates", lambda backend: ["@py"])
    monkeypatch.setattr(mp, "Pipe", broken_pipe)
    with pytest.raises(transport.TransportError, match="crashed"):
        transport.scan_resources(1, _target=_no_answer)


def test_scan_child_filters_serial_before_idn_and_closes(monkeypatch):
    sent, closed, queried = [], [], []
    monkeypatch.setattr(transport, "_list_on", lambda candidates: ["ASRL1", "asrl2", "USB1", "TCPIP1"])

    def idn(address, candidates):
        assert sent[0] == ["USB1", "TCPIP1"]
        queried.append((address, candidates))
        return "Keysight,N6705C,serial,fw" if address == "USB1" else ""

    monkeypatch.setattr(transport, "_idn_of", idn)
    transport._scan_child(SimpleNamespace(send=sent.append, close=lambda: closed.append(True)), ["@py"])
    assert queried == [("USB1", ["@py"]), ("TCPIP1", ["@py"])]
    assert sent == [["USB1", "TCPIP1"], ("USB1", "Keysight,N6705C,serial,fw"), ("TCPIP1", "")]
    assert closed == [True]


@pytest.mark.parametrize("failure", ["open", "encoding", "query", "empty"])
@pytest.mark.parametrize("answer", ["Keysight,N6705C,非ASCII,fw", ""])
def test_idn_explicit_backends_encoding_and_close(monkeypatch, failure, answer):
    opened, closed, commands = [], [], []

    class Instrument:
        @property
        def encoding(self):
            return self._encoding

        @encoding.setter
        def encoding(self, value):
            if failure == "encoding" and len(opened) == 1:
                raise OSError("encoding failed")
            self._encoding = value

    class FakeTransport:
        def __init__(self, resource, *, backend, timeout_ms):
            assert resource == "USB1" and timeout_ms == 2000
            assert backend != "auto"
            opened.append(backend)
            if failure == "open" and backend == "":
                raise OSError("open failed")
            self._inst = Instrument()
            self.backend = backend

        def query(self, command):
            assert self._inst.encoding == "latin-1"
            commands.append(command)
            if self.backend == "":
                if failure == "empty":
                    return ""
                raise OSError("query failed")
            if not answer:
                raise OSError("no reply")
            return answer

        def close(self):
            closed.append(self.backend)

    monkeypatch.setattr(transport, "VisaTransport", FakeTransport)
    assert transport._idn_of("USB1", ["", "@py"]) == answer
    assert opened == ["", "@py"]
    assert closed == (["@py"] if failure == "open" else ["", "@py"])
    assert commands and set(commands) == {"*IDN?"}


def _partial_hang(conn, candidates):
    conn.send(["USB1", "TCPIP1", "USB2"])
    conn.send(("TCPIP1", "Keysight,N6705C,serial,fw"))
    time.sleep(60)


def _partial_crash(conn, candidates):
    conn.send(["USB1", "TCPIP1", "USB2"])
    conn.send(("TCPIP1", "Keysight,N6705C,serial,fw"))
    os._exit(7)


@pytest.mark.parametrize("target", [_partial_hang, _partial_crash])
def test_scan_returns_partial_after_list(monkeypatch, target):
    monkeypatch.setattr(transport, "_candidates", lambda backend: ["@py"])
    before = {p.pid for p in mp.active_children()}
    start = time.monotonic()
    assert transport.scan_resources(1, _target=target) == [
        ("USB1", ""), ("TCPIP1", "Keysight,N6705C,serial,fw"), ("USB2", ""),
    ]
    assert time.monotonic() - start < 4
    assert {p.pid for p in mp.active_children()} == before


@pytest.mark.parametrize("failure", ["start", "poll", "recv", "timeout"])
@pytest.mark.parametrize("survives_terminate", [False, True])
def test_native_probe_cleans_up_pipes_and_child(monkeypatch, failure, survives_terminate):
    closed, events = set(), []

    def fail(stage):
        if failure == stage:
            raise OSError(f"injected {stage} failure")

    class Process:
        alive = False

        def __init__(self, **kwargs):
            pass

        def start(self):
            fail("start")
            self.alive = True

        def is_alive(self):
            return self.alive

        def terminate(self):
            events.append("terminate")
            self.alive = survives_terminate

        def kill(self):
            events.append("kill")
            self.alive = False

        def join(self, timeout=None):
            assert timeout is not None, "unbounded join"

    def poll(timeout):
        fail("poll")
        return failure != "timeout"

    parent = SimpleNamespace(poll=poll, recv=lambda: fail("recv"), close=lambda: closed.add("parent"))
    child = SimpleNamespace(close=lambda: closed.add("child"))
    monkeypatch.setattr(mp, "Pipe", lambda duplex: (parent, child))
    monkeypatch.setattr(mp, "Process", Process)
    monkeypatch.setattr(transport, "_native_backend_safe_cache", None)

    assert transport._native_backend_safe(0.1) is False
    assert closed == {"parent", "child"}
    if failure == "start":
        assert events == []
    else:
        assert events == ["terminate"] + ["kill"] * survives_terminate

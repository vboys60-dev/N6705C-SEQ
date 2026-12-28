"""SOCKET binary queries read definite-length blocks by byte count."""

import sys
from types import SimpleNamespace

import pytest

from n6705c.core import transport
from n6705c.core.parsing import split_block_list

SOCKET = "TCPIP0::192.0.2.1::5025::SOCKET"


class Instrument:
    """Byte stream where read_raw() stops at the first 0x0A, as a raw socket does."""

    def __init__(self, data):
        self.data = bytearray(data)
        self.raw_reads = 0

    def write(self, command):
        pass

    def read_bytes(self, count, break_on_termchar=False):
        assert break_on_termchar is False
        assert count <= len(self.data), "would block until VISA timeout"
        chunk = bytes(self.data[:count])
        del self.data[:count]
        return chunk

    def read_raw(self):
        self.raw_reads += 1
        assert self.data, "would block until VISA timeout"
        end = self.data.find(b"\n") + 1 or len(self.data)
        chunk = bytes(self.data[:end])
        del self.data[:end]
        return chunk


def open_transport(monkeypatch, data, resource=SOCKET):
    inst = Instrument(data)
    manager = SimpleNamespace(open_resource=lambda resource: inst)
    monkeypatch.setitem(sys.modules, "pyvisa", SimpleNamespace(ResourceManager=lambda backend: manager))
    return transport.VisaTransport(resource, backend="test"), inst


@pytest.mark.parametrize("response,payloads", [
    (b"#16a\nb\r\n,\n", [b"a\nb\r\n,"]),
    (b"#210\n123456789\r\n", [b"\n123456789"]),
    (b"#13a\nb,#12\n\n,#11#\n", [b"a\nb", b"\n\n", b"#"]),
    (b"#10\n", [b""]),
    (b"#10,#10\n", [b"", b""]),
])
def test_socket_reads_complete_blocks(monkeypatch, response, payloads):
    link, inst = open_transport(monkeypatch, response + b"NEXT\n")
    result = link.query_binary("FETC?")
    assert result == response
    assert split_block_list(result) == payloads
    assert inst.data == b"NEXT\n"
    assert inst.raw_reads == 0


@pytest.mark.parametrize("response,raw_reads", [(b"+1.5\n", 1), (b"\n", 0)])
def test_socket_non_block_response_keeps_first_byte(monkeypatch, response, raw_reads):
    link, inst = open_transport(monkeypatch, response)
    assert link.query_binary("FETC?") == response
    assert inst.raw_reads == raw_reads


@pytest.mark.parametrize("response", [
    b"#0abc\n", b"#x12\n", b"#2 1a\n", b"#2-1\n", b"#11a;", b"#11a\rX", b"#11a,x",
])
def test_socket_malformed_block_raises(monkeypatch, response):
    link, _ = open_transport(monkeypatch, response)
    with pytest.raises(ValueError) as caught:
        link.query_binary("FETC?")
    assert isinstance(caught.value, transport.TransportError)


def test_non_socket_still_uses_read_raw(monkeypatch):
    link, inst = open_transport(monkeypatch, b"#13abc\n", resource="USB0::1::2::X::INSTR")
    assert link.query_binary("FETC?") == b"#13abc\n"
    assert inst.raw_reads == 1

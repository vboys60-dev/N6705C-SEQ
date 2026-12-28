"""Sequence bridge checks with fake dialogs and instruments."""

import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from n6705c.core.group import InstrumentGroup
from n6705c.core.session import ErrorQueueError
from n6705c_seq import form, i18n, web_seq, webgui
from n6705c_seq.analysis import contracts
from n6705c_seq.execute import DEMO_SLOTS, OutputsNotConfirmedOff, PlanRejected, PlanStopped
from n6705c_seq.web_seq import SeqApi


def _legacy_events(api):
    return [event for event in api.poll() if event[0] != "state"]


class _Api(SeqApi, webgui._Core):
    pass


class _Window:
    def __init__(self):
        self.confirm = True
        self.path = None
        self.calls = []

    def create_confirmation_dialog(self, title, text):
        self.calls.append((title, text))
        return self.confirm

    def create_file_dialog(self, *args, **kwargs):
        return self.path


@pytest.fixture
def api(tmp_path, monkeypatch):
    original = i18n.lang
    value = _Api(tmp_path / "config.json")
    i18n.set_lang("en")
    value._window = _Window()
    monkeypatch.setattr(web_seq, "detect_model", lambda resource, **kwargs: "N6705C")
    yield value
    i18n.set_lang(original)


@pytest.fixture
def threads(monkeypatch):
    pending = []

    class Thread:
        def __init__(self, *, target, args, daemon):
            assert daemon is True
            self.target, self.args = target, args

        def start(self):
            pending.append(self)

        def run(self):
            self.target(*self.args)

    monkeypatch.setattr(web_seq, "threading", SimpleNamespace(Thread=Thread))
    return pending


@pytest.fixture
def blind_transport(monkeypatch):
    calls = []

    class Transport:
        def __init__(self, resource, *, timeout_ms):
            assert timeout_ms == web_seq.OFF_TIMEOUT_MS
            self.resource = resource
            calls.append((resource, "open"))

        def write(self, command):
            calls.append((self.resource, command))

        def close(self):
            calls.append((self.resource, "close"))

    monkeypatch.setattr(web_seq, "VisaTransport", Transport)
    return calls


def _raw(count=1):
    return form.default_raw(count)


def _results(api):
    return [event for event in _legacy_events(api) if event[0] == "result"]


def _group(api, monkeypatch):
    closed = []
    group = SimpleNamespace(instruments=[SimpleNamespace(close=lambda: closed.append((api._gate.state()[0] == "power")))])
    monkeypatch.setattr(web_seq, "connect_group", lambda resources, **kwargs: group)
    return group, closed


def test_meta_preview_and_invalid_fields(api):
    meta = api.seq_meta()
    assert meta == {"frames": 2, "channels_per_frame": 4, "palette": form.PALETTE,
                    "columns": [list(c) for c in form.COLUMNS], "rows": _raw(8)}
    assert api.seq_preview(12, _raw(), False) == {"rev": 12, **form.seq_view(form.parse_rows(_raw()), False, {})}
    meta["rows"][0]["name"] = "changed"
    assert api.seq_meta()["rows"][0]["name"] == "CH1"
    raw = _raw()
    raw[0]["rise"] = "bad"
    preview = api.seq_preview(13, raw, True)
    assert preview["rev"] == 13 and preview["lanes"] == [] and preview["ticks"] == []
    assert preview["t_end"] == 1.0 and "Rise" in preview["message"]
    assert api.seq_run(raw, [], True, False, False) == {"error": preview["message"], "title": i18n.tr("invalid_field")}
    assert not (api._gate.state()[0] == "power") and not api._window.calls


def test_csv_roundtrip_cancel_capacity_and_invalid_current(api, tmp_path):
    assert api.seq_open_csv(_raw()) == {"cancelled": True}
    assert api.seq_save_csv(_raw()) == {"cancelled": True}
    api._window.path = str(tmp_path / "sequence")
    raw = _raw(2)
    raw[0]["name"] = "<rail>"
    raw[0]["limit"] = "0.125"
    assert api.seq_save_csv(raw) == {}
    assert (tmp_path / "sequence.csv").exists()
    api._window.path += ".csv"
    assert api.seq_open_csv(_raw(2)) == {"rows": raw}
    assert "error" in api.seq_open_csv(_raw())
    invalid = _raw(3)
    invalid[0]["delay"] = "bad"
    loaded = api.seq_open_csv(invalid)["rows"]
    assert loaded[:2] == raw and loaded[2]["enabled"] is False
    assert api.seq_save_csv(invalid).get("error")
    api._window.path = str(tmp_path / "missing.csv")
    assert api.seq_open_csv(_raw()).get("error")


@pytest.mark.parametrize("method,args", [
    ("seq_preview", (True, _raw(), False)),
    ("seq_preview", (0, _raw(), 0)),
    ("seq_preview", (0, {}, False)),
    ("seq_open_csv", ([{}],)),
    ("seq_save_csv", ([{**_raw()[0], "enabled": 1}],)),
    ("seq_run", (_raw(), "address", True, False, False)),
    ("seq_run", (_raw(), [None], True, False, False)),
    ("seq_run", (_raw(), [], 1, False, False)),
    ("seq_run", (_raw(), [], True, "false", False)),
    ("seq_run", (_raw(), [], True, False, None)),
    ("test_connection", (("address",), False)),
    ("test_connection", ([], None)),
    ("all_off", ([1], False)),
    ("all_off", ([], 0)),
    ("scan_instruments", (1,)),
])
def test_bridge_types_raise_typeerror(api, method, args):
    with pytest.raises(TypeError):
        getattr(api, method)(*args)
    assert not (api._gate.state()[0] == "power")


def test_no_channel_missing_addresses_and_busy(api, threads):
    raw = _raw()
    raw[0]["enabled"] = False
    assert api.seq_run(raw, [], True, False, False) == {"error": i18n.tr("enable_channel"), "title": i18n.tr("no_channel")}
    for addresses in ([], ["x"], ["x", " "]):
        assert api.seq_run(_raw(8), addresses, False, False, False) == {"error": i18n.tr("address_required", frames=2), "title": i18n.tr("missing_address")}
    token = api._reserve("power")
    assert token
    assert api.seq_run(_raw(), [], True, False, False) == {"error": i18n.tr("busy_body")}
    assert api.test_connection([], True) == {"error": i18n.tr("busy_body")}
    assert api.all_off(["x"], False) == {"error": i18n.tr("busy_body")}
    assert threads == []


@pytest.mark.parametrize("operation", ["run", "off"])
def test_confirmation_cancel_releases(api, threads, operation):
    api._window.confirm = False
    result = (api.seq_run(_raw(), ["x"], False, False, False) if operation == "run"
              else api.all_off(["x"], False))
    assert result == {"cancelled": True}
    assert _legacy_events(api) == [["busy", True], ["busy", False]]
    assert not (api._gate.state()[0] == "power") and not threads and not api._config_path.exists()


def test_snapshot_frozen_before_confirmation(api, threads, monkeypatch):
    raw, addresses = _raw(), [" first ", "second"]
    calls = []
    _, closed = _group(api, monkeypatch)

    def confirm(title, text):
        assert (api._gate.state()[0] == "power")
        raw[0]["high"] = "99"
        addresses[:] = ["later"]
        return True

    api._window.create_confirmation_dialog = confirm
    monkeypatch.setattr(web_seq, "run_plan", lambda group, rows, **kw: calls.append((rows, kw)) or SimpleNamespace(stopped=False))
    assert api.seq_run(raw, addresses, False, True, True) == {}
    assert (api._gate.state()[0] == "power")
    assert api.config()["resources"] == [" first ", "second"]
    thread = threads.pop()
    assert thread.args[2] == ["first"]
    thread.run()
    assert calls[0][0][0].high_v == 12
    assert callable(calls[0][1].pop("on_cleanup"))
    assert callable(calls[0][1].pop("on_warning"))
    assert calls[0][1].pop("stop") is api._stop
    assert calls[0][1] == {"hold_dc": True, "capture": {}}
    assert closed == [True] and not (api._gate.state()[0] == "power")
    assert _legacy_events(api)[-1] == ["busy", False]


@pytest.mark.parametrize("failure", [RuntimeError("boom"), PlanRejected("bad plan"), OutputsNotConfirmedOff("unknown")])
def test_worker_failure_notes_and_close_before_release(api, threads, monkeypatch, failure):
    _, closed = _group(api, monkeypatch)

    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(web_seq, "run_plan", fail)
    assert api.seq_run(_raw(), ["x"], False, False, False) == {}
    threads.pop().run()
    expected = ("" if isinstance(failure, OutputsNotConfirmedOff) else i18n.tr("rejected")
                if isinstance(failure, PlanRejected) else i18n.tr("forced_off"))
    assert _results(api) == [["result", "error", i18n.tr("run_result"), str(failure) + expected]]
    assert closed == [True] and not (api._gate.state()[0] == "power")


def test_stop_during_setup_reports_stopped_not_error(api, threads, monkeypatch):
    _, closed = _group(api, monkeypatch)

    def fail(*args, **kwargs):
        raise PlanStopped("stopped before start")

    monkeypatch.setattr(web_seq, "run_plan", fail)
    assert api.seq_run(_raw(), ["x"], False, False, False) == {}
    threads.pop().run()
    assert _results(api) == [["result", "info", i18n.tr("run_result"), i18n.tr("sequence_stopped")]]
    assert closed == [True]


def test_connection_failure_and_startup_failure_release(api, threads, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("unavailable")

    monkeypatch.setattr(web_seq, "connect_group", fail)
    assert api.seq_run(_raw(), ["x"], False, False, False) == {}
    threads.pop().run()
    assert _results(api)[0][3] == i18n.tr("connection_error", error="unavailable")
    assert not (api._gate.state()[0] == "power")
    monkeypatch.setattr(api, "_stop", SimpleNamespace(clear=fail))
    assert api.seq_run(_raw(), ["x"], False, False, False) == {"error": "unavailable"}
    assert not (api._gate.state()[0] == "power") and not threads


def test_capture_overlay_and_capture_error(api, threads, monkeypatch):
    _group(api, monkeypatch)

    def run(group, rows, *, capture, hold_dc, on_cleanup, on_warning, stop):
        assert callable(on_cleanup)
        assert callable(on_warning)
        capture.update({1: (0.001, [0, 1, 2]), "error": "partial"})
        return SimpleNamespace(stopped=False)

    monkeypatch.setattr(web_seq, "run_plan", run)
    api._measured["seq"] = {2: (1, [4])}
    assert api.seq_run(_raw(), ["x"], False, True, True) == {}
    assert api._measured["seq"] == {}
    threads.pop().run()
    events = _legacy_events(api)
    result = next(e for e in events if e[0] == "result")
    assert result[1] == "warning" and i18n.tr("sequence_done") in result[3]  # hold_dc, but off
    assert ["measured", "seq"] in events
    assert api._measured["seq"] == {1: (0.001, [0, 1, 2])}
    assert "partial" in next(e[3] for e in events if e[0] == "result")
    assert api.seq_preview(1, _raw(), False)["lanes"][0]["measured"] == [[0, 0], [1, 1], [2, 2]]


def test_seq_worker_emits_slew_warning_before_success(api, threads, monkeypatch):
    group = InstrumentGroup.demo(frames=1, slots=DEMO_SLOTS)
    group.instruments[0].session.write_checked("VOLT:SLEW 2,(@1)")
    monkeypatch.setattr(web_seq.InstrumentGroup, "demo", lambda **kwargs: group)
    assert api.seq_run(_raw(), [], True, False, False) == {}
    threads.pop().run()
    results = _results(api)
    assert [event[1] for event in results] == ["warning", "info"]
    assert results[0][3] == i18n.tr("slew_warning", channel="F1:CH1", actual=2.0, required=4000.0)
    assert not (api._gate.state()[0] == "power")


def test_e36441a_stop_during_setup_reports_stopped(api, threads, monkeypatch):
    monkeypatch.setattr(web_seq, "detect_model", lambda resource: "E36441A")

    def fail(*args, **kwargs):
        raise PlanStopped("stopped before start")

    monkeypatch.setattr(web_seq, "run_resources", fail)
    api.seq_run(_raw(), ["x"], False, False, False)
    threads.pop().run()
    assert _results(api) == [["result", "info", i18n.tr("run_result"), i18n.tr("sequence_stopped")]]


def test_unwritable_config_warns_but_run_starts(api, threads, monkeypatch):
    def deny(*args, **kwargs):
        raise PermissionError("read-only")

    monkeypatch.setattr(form, "save_config", deny)
    assert api.seq_run(_raw(), ["x"], True, False, False) == {}
    assert len(threads) == 1
    assert _results(api) == [["result", "warning", i18n.tr("run_result"), "read-only"]]


def test_e36441a_uses_own_runner_and_refuses_capture(api, threads, monkeypatch):
    calls = []
    monkeypatch.setattr(web_seq, "detect_model", lambda resource: "E36441A")
    monkeypatch.setattr(web_seq, "run_resources", lambda resources, rows, hold_dc, on_cleanup, stop, on_warning=None: calls.append((resources, hold_dc)))
    monkeypatch.setattr(web_seq, "connect_group", lambda *args: pytest.fail("N6705C path used"))
    for capture in (False, True):
        api.seq_run(_raw(), ["x"], False, True, capture)
        threads.pop().run()
        results = _results(api)
        assert results == [["result", "error" if capture else "info", i18n.tr("run_result"),
                            i18n.tr("e36441a_no_capture" if capture else "sequence_hold_done")]]
        assert not (api._gate.state()[0] == "power")
    assert calls == [(["x"], True)]


def test_e36441a_restore_warning_shown_then_done(api, threads, monkeypatch):
    monkeypatch.setattr(web_seq, "detect_model", lambda resource: "E36441A")

    def run(*args, **kwargs):
        kwargs["on_warning"]("restore problem")

    monkeypatch.setattr(web_seq, "run_resources", run)
    assert api.seq_run(_raw(), ["x"], False, False, False) == {}
    threads.pop().run()
    assert _results(api) == [
        ["result", "warning", i18n.tr("run_result"), "restore problem"],
        ["result", "info", i18n.tr("run_result"), i18n.tr("sequence_done")],
    ]


def test_e36441a_stop_after_hold_completed_still_reports_hold_done(api, threads, monkeypatch):
    monkeypatch.setattr(web_seq, "detect_model", lambda resource: "E36441A")

    def run(*args, **kwargs):
        kwargs["stop"].set()  # arrives while the runner is closing
        return False

    monkeypatch.setattr(web_seq, "run_resources", run)
    assert api.seq_run(_raw(), ["x"], False, True, False) == {}
    threads.pop().run()
    assert _results(api) == [["result", "info", i18n.tr("run_result"), i18n.tr("sequence_hold_done")]]


def test_mixed_models_rejected_before_runners(api, threads, monkeypatch):
    monkeypatch.setattr(web_seq, "detect_model", lambda resource: {"first": "N6705C", "second": "E36441A"}[resource])
    monkeypatch.setattr(web_seq, "connect_group", lambda *args: pytest.fail("settings path opened"))
    monkeypatch.setattr(web_seq, "run_resources", lambda *args, **kw: pytest.fail("settings path opened"))
    api.seq_run(_raw(8), ["first", "second"], False, False, False)
    threads.pop().run()
    assert "mixed instrument models" in _results(api)[0][3]
    assert not (api._gate.state()[0] == "power")


@pytest.mark.parametrize("model", ["N6705C", "E36441A"])
def test_all_off_routes_and_closes(api, threads, monkeypatch, model):
    calls = []

    def detect(resource, *, timeout_ms):
        calls.append(("detect", resource, timeout_ms))
        return model

    monkeypatch.setattr(web_seq, "detect_model", detect)
    group = InstrumentGroup.demo(frames=1, slots=DEMO_SLOTS)
    original_close = group.instruments[0].close

    def close():
        assert (api._gate.state()[0] == "power")
        calls.append("close")
        original_close()

    monkeypatch.setattr(group.instruments[0], "close", close)
    def connect(resources, *, timeout_ms):
        calls.append(("connect", resources, timeout_ms))
        return group

    monkeypatch.setattr(web_seq, "connect_group", connect)
    monkeypatch.setattr(web_seq, "outputs_off", lambda value: calls.append(("off", value)))
    monkeypatch.setattr(web_seq, "off_resources",
                        lambda resources, *, timeout_ms, on_warning=None: calls.append(("off_resources", resources, timeout_ms)))
    assert api.all_off([" x ", ""], False) == {}
    threads.pop().run()
    assert web_seq.OFF_TIMEOUT_MS == 3000
    assert calls == [("detect", "x", web_seq.OFF_TIMEOUT_MS)] + (
        [("connect", ["x"], web_seq.OFF_TIMEOUT_MS), ("off", group), "close"]
        if model == "N6705C" else [("off_resources", ["x"], web_seq.OFF_TIMEOUT_MS)])
    assert _results(api) == [["result", "info", i18n.tr("run_result"), i18n.tr("off_done")]]
    assert not (api._gate.state()[0] == "power")


def test_all_off_rearms_timeout_for_each_resource(api, threads, monkeypatch):
    monkeypatch.setattr(contracts, "POWER_FINISH_TIMEOUT_S", 0.25)
    detected = []

    def detect(resource, *, timeout_ms):
        assert timeout_ms == web_seq.OFF_TIMEOUT_MS
        detected.append(resource)
        time.sleep(0.12)
        return "E36441A"

    monkeypatch.setattr(web_seq, "detect_model", detect)
    monkeypatch.setattr(web_seq, "off_resources", lambda resources, **kwargs: None)
    assert api.all_off(["first", "second", "third"], False) == {}
    threads.pop().run()
    assert detected == ["first", "second", "third"]
    assert api._gate.state()[0] == "idle"
    assert _results(api) == [["result", "info", i18n.tr("run_result"), i18n.tr("off_done")]]


def test_all_off_mixed_models(api, threads, monkeypatch):
    calls = []
    group, closed = _group(api, monkeypatch)

    def detect(resource, *, timeout_ms):
        assert timeout_ms == web_seq.OFF_TIMEOUT_MS
        calls.append(("detect", resource))
        return {"first": "E36441A", "second": "N6705C"}[resource]

    def connect(resources, *, timeout_ms):
        assert timeout_ms == web_seq.OFF_TIMEOUT_MS
        calls.append(("connect", resources))
        return group

    def off(resources, *, timeout_ms, on_warning=None):
        assert timeout_ms == web_seq.OFF_TIMEOUT_MS
        calls.append(("off_resources", resources))

    monkeypatch.setattr(web_seq, "detect_model", detect)
    monkeypatch.setattr(web_seq, "connect_group", connect)
    monkeypatch.setattr(web_seq, "off_resources", off)
    monkeypatch.setattr(web_seq, "outputs_off", lambda value: calls.append(("outputs_off", value)))
    assert api.all_off(["first", "second"], False) == {}
    threads.pop().run()
    assert calls == [("detect", "first"), ("off_resources", ["first"]),
                     ("detect", "second"), ("connect", ["second"]), ("outputs_off", group)]
    assert closed == [True]
    assert _results(api) == [["result", "info", i18n.tr("run_result"), i18n.tr("off_done")]]
    assert not (api._gate.state()[0] == "power")


@pytest.mark.parametrize("stage", ["detect", "connect", "off", "off_resources"])
def test_all_off_failure_continues_to_next_resource(api, threads, monkeypatch, blind_transport, stage):
    group, closed = _group(api, monkeypatch)
    calls = []
    blind_calls = []
    original_blind_off = web_seq._blind_off

    def blind_off(resource):
        blind_calls.append(resource)
        original_blind_off(resource)

    monkeypatch.setattr(web_seq, "_blind_off", blind_off)

    def detect(resource, *, timeout_ms):
        assert timeout_ms == web_seq.OFF_TIMEOUT_MS
        calls.append(("detect", resource))
        if resource == "first" and stage == "detect":
            raise TimeoutError("detect timed out")
        return "E36441A" if resource == "first" and stage == "off_resources" else "N6705C"

    def connect(resources, *, timeout_ms):
        assert timeout_ms == web_seq.OFF_TIMEOUT_MS
        calls.append(("connect", resources))
        if resources == ["first"] and stage == "connect":
            raise ErrorQueueError("error queue undecodable", errors=[], response="bad bytes")
        return group

    def off(value):
        calls.append(("outputs_off", value))
        if stage == "off" and calls.count(("outputs_off", value)) == 1:
            raise RuntimeError("off failed")

    def off_resources(resources, *, timeout_ms, on_warning=None):
        assert resources == ["first"] and timeout_ms == web_seq.OFF_TIMEOUT_MS
        raise TimeoutError("off_resources timed out")

    monkeypatch.setattr(web_seq, "detect_model", detect)
    monkeypatch.setattr(web_seq, "connect_group", connect)
    monkeypatch.setattr(web_seq, "outputs_off", off)
    monkeypatch.setattr(web_seq, "off_resources", off_resources)
    assert api.all_off(["first", "second"], False) == {}
    threads.pop().run()
    assert calls[-3:] == [("detect", "second"), ("connect", ["second"]), ("outputs_off", group)]
    results = _results(api)
    assert len(results) == 1 and results[0][1] == "error"
    error = ("error queue undecodable" if stage == "connect"
             else f"{stage} " + ("failed" if stage == "off" else "timed out"))
    assert results[0][3] == f"1/2 ok\n1: first: {error}; blind OFF sent, not confirmed"
    assert blind_calls == ["first"]
    assert blind_transport == [("first", "open")] + [
        ("first", f"OUTP OFF,(@{channel})") for channel in range(1, 5)
    ] + [("first", "close")]
    assert closed == ([True, True] if stage == "off" else [True])
    assert not (api._gate.state()[0] == "power")


def test_all_off_aggregates_failures(api, threads, monkeypatch, blind_transport):
    def detect(resource, *, timeout_ms):
        assert timeout_ms == web_seq.OFF_TIMEOUT_MS
        raise TimeoutError(f"{resource} timed out")

    monkeypatch.setattr(web_seq, "detect_model", detect)
    assert api.all_off(["first", "second"], False) == {}
    threads.pop().run()
    assert _results(api) == [["result", "error", i18n.tr("run_result"),
                              "0/2 ok\n1: first: first timed out; blind OFF sent, not confirmed"
                              "\n2: second: second timed out; blind OFF sent, not confirmed"]]
    assert not (api._gate.state()[0] == "power")


@pytest.mark.parametrize("close_fails", [False, True])
def test_blind_off_write_failure_continues_and_closes(monkeypatch, close_fails):
    calls = []

    class Transport:
        def __init__(self, resource, *, timeout_ms):
            assert resource == "first" and timeout_ms == web_seq.OFF_TIMEOUT_MS

        def write(self, command):
            calls.append(command)
            if command == "OUTP OFF,(@2)":
                raise OSError("write failed")

        def close(self):
            calls.append("close")
            if close_fails:
                raise OSError("close failed")

    monkeypatch.setattr(web_seq, "VisaTransport", Transport)
    web_seq._blind_off("first")
    assert calls == [f"OUTP OFF,(@{channel})" for channel in range(1, 5)] + ["close"]


def test_all_off_blind_transport_open_failure(api, threads, monkeypatch):
    calls = []

    def detect(resource, *, timeout_ms):
        raise TimeoutError("detect timed out")

    def transport(resource, *, timeout_ms):
        assert timeout_ms == web_seq.OFF_TIMEOUT_MS
        calls.append(resource)
        raise OSError("transport unavailable")

    monkeypatch.setattr(web_seq, "detect_model", detect)
    monkeypatch.setattr(web_seq, "VisaTransport", transport)
    assert api.all_off(["first", "second"], False) == {}
    threads.pop().run()
    assert calls == ["first", "second"]
    assert _results(api) == [["result", "error", i18n.tr("run_result"),
                              "0/2 ok\n1: first: detect timed out; blind OFF failed: transport unavailable"
                              "\n2: second: detect timed out; blind OFF failed: transport unavailable"]]
    assert not (api._gate.state()[0] == "power")


def test_all_off_demo_or_empty_is_immediate(api, threads):
    for addresses, demo in [(["x"], True), ([" "], False)]:
        assert api.all_off(addresses, demo) == {"info": i18n.tr("off_demo")}
    assert not threads and not (api._gate.state()[0] == "power") and not api._window.calls and not _legacy_events(api)


@pytest.mark.parametrize("model", ["N6705C", "E36441A"])
def test_connection_status_kind_and_no_confirmation(api, threads, monkeypatch, model):
    monkeypatch.setattr(web_seq, "detect_model", lambda resource: model)
    group = InstrumentGroup.demo(frames=1, slots=DEMO_SLOTS)
    closed = []
    monkeypatch.setattr(group.instruments[0], "close", lambda: closed.append((api._gate.state()[0] == "power")))
    monkeypatch.setattr(web_seq, "connect_group", lambda resources: group)
    assert api.test_connection(["x", ""], False) == {}
    assert not api._window.calls
    threads.pop().run()
    events = _legacy_events(api)
    assert ["status", 1, i18n.tr("not_set")] in events
    assert any(e[:2] == ["status", 0] and e[2].startswith("✔ ") for e in events)
    assert ["kind", model] in events and api._kind == model
    assert closed == ([True] if model == "N6705C" else [])
    assert events[-1] == ["busy", False] and not (api._gate.state()[0] == "power")


def test_connection_errors_and_demo(api, threads, monkeypatch):
    def fail(resource):
        raise RuntimeError("offline\nmore details")

    monkeypatch.setattr(web_seq, "detect_model", fail)
    api.test_connection(["x"], False)
    threads.pop().run()
    events = _legacy_events(api)
    assert ["status", 0, "✘ offline"] in events
    assert ["result", "error", i18n.tr("connection_failed"),
            i18n.tr("frame_connection_error", number=1, error="offline\nmore details")] in events
    assert not (api._gate.state()[0] == "power")
    api.test_connection(["", ""], True)
    threads.pop().run()
    assert api._kind == "N6705C" and not (api._gate.state()[0] == "power")
    assert sum(e[0] == "status" and e[2].startswith("✔ ") for e in _legacy_events(api)) == 2


def test_public_surface():
    assert {key for key in dir(SeqApi) if not key.startswith("_")} == {
        "seq_meta", "seq_preview", "seq_open_csv", "seq_save_csv", "seq_run", "seq_stop", "test_connection", "all_off", "scan_instruments",
    }


def test_sources_have_no_cjk_text():
    source = Path(web_seq.__file__)
    for path in (source, source.parent / "web" / "seq.js", source.parent / "web" / "seq.css", Path(__file__)):
        assert not re.search(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]", path.read_text(encoding="utf-8")), path


def test_translation_keys():
    source = Path(web_seq.__file__)
    python = source.read_text(encoding="utf-8")
    js = (source.parent / "web" / "seq.js").read_text(encoding="utf-8")
    keys = re.findall(r'tr\("([^"\n]+)"', python) + re.findall(r'App\.t\("([^"\n]+)"', js)
    keys += re.findall(r'data-i18n="([^"\n]+)"', js)
    keys += re.findall(r'el\("[^"\n]+", [^,\n]+, "([a-z_]+)"', js)
    keys += re.findall(r'checkbox\([^,\n]+, "([a-z_]+)"', js)
    keys += [title for _, title in form.COLUMNS] + ["enabled", "color", "frame_channel"]
    assert set(keys) <= i18n.STRINGS.keys()


@pytest.mark.parametrize("operation", ["run", "off"])
def test_dialog_exception_releases(api, threads, monkeypatch, operation):
    def fail(*args):
        raise RuntimeError("dialog failed")

    monkeypatch.setattr(api._window, "create_confirmation_dialog", fail)
    response = (api.seq_run(_raw(), ["x"], False, False, False) if operation == "run"
                else api.all_off(["x"], False))
    assert response == {"error": "dialog failed"}
    assert not (api._gate.state()[0] == "power") and not threads
    assert _legacy_events(api) == [["busy", True], ["busy", False]]


def test_thread_start_failure_releases(api, monkeypatch):
    def fail(**kwargs):
        assert kwargs["daemon"] is True
        raise RuntimeError("thread failed")

    monkeypatch.setattr(web_seq.threading, "Thread", fail)
    assert api.seq_run(_raw(), [], True, False, False) == {"error": "thread failed"}
    assert not (api._gate.state()[0] == "power")
    assert _legacy_events(api)[-1] == ["busy", False]


@pytest.mark.parametrize("stage", ["detect", "connect", "off", "close"])
def test_all_off_failures_release(api, threads, monkeypatch, blind_transport, stage):
    _, closed = _group(api, monkeypatch)

    def fail(*args, **kwargs):
        raise RuntimeError("failed")

    if stage == "detect":
        monkeypatch.setattr(web_seq, "detect_model", fail)
    elif stage == "connect":
        monkeypatch.setattr(web_seq, "connect_group", fail)
    elif stage == "off":
        monkeypatch.setattr(web_seq, "outputs_off", fail)
    else:
        def close():
            assert (api._gate.state()[0] == "power")
            closed.append(True)
            raise RuntimeError("close failed")

        group, closed = _group(api, monkeypatch)
        monkeypatch.setattr(group.instruments[0], "close", close)
    if stage != "off":
        monkeypatch.setattr(web_seq, "outputs_off", lambda group: None)
    api.all_off(["x"], False)
    threads.pop().run()
    events = _legacy_events(api)
    assert any(e[:2] == ["result", "error"] and "failed" in e[3] for e in events)
    assert closed == ([True] if stage in ("off", "close") else [])
    assert events[-1] == ["busy", False] and not (api._gate.state()[0] == "power")


def test_demo_run_uses_group_and_releases(api, threads, monkeypatch):
    calls = []
    group, closed = _group(api, monkeypatch)

    def demo(*, frames, slots):
        calls.append((frames, slots))
        return group

    monkeypatch.setattr(web_seq.InstrumentGroup, "demo", demo)
    monkeypatch.setattr(web_seq, "run_plan", lambda group, rows, **kwargs: SimpleNamespace(stopped=False))
    assert api.seq_run(_raw(8), [], True, False, False) == {}
    threads.pop().run()
    assert calls == [(2, DEMO_SLOTS)] and closed == [True]
    assert _results(api) == [["result", "info", i18n.tr("run_result"), i18n.tr("sequence_done")]]
    assert not (api._gate.state()[0] == "power")


@pytest.mark.parametrize("method", ["seq_run", "test_connection", "all_off"])
def test_config_save_matches_tk(api, threads, method):
    addresses = [" first ", "second"]
    if method == "seq_run":
        response = api.seq_run(_raw(), addresses, False, False, False)
    else:
        response = getattr(api, method)(addresses, False)
    assert response == {}
    assert api._config_path.exists() is (method != "all_off")
    if method != "all_off":
        assert form.load_config(api._config_path)["resources"] == addresses
    assert len(threads) == 1


def test_save_validation_title_and_write_error_default(api, monkeypatch):
    raw = _raw()
    raw[0]["rise"] = "bad"
    assert api.seq_save_csv(raw)["title"] == i18n.tr("invalid_field")
    assert not api._window.calls
    api._window.path = "unused.csv"

    def fail(*args):
        raise OSError("write failed")

    monkeypatch.setattr(web_seq, "write_csv", fail)
    assert api.seq_save_csv(_raw()) == {"error": "write failed"}


def test_javascript_language_kind_thin_lanes_and_theme():
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is unavailable")
    script = r'''
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const painted = [], strokes = [], fills = [], timers = [], listeners = {}, events = [], observers = [];
class Node {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.dataset = {}; this.style = {};
    this.events = {}; this.attributes = {}; this.value = ""; this.checked = false;
    this.disabled = false; this.clientWidth = 600; this.clientHeight = 200;
    this.classList = {add() {}, toggle() {}};
  }
  appendChild(child) { child.parent = this; this.children.push(child); }
  append(child) { this.appendChild(child); }
  replaceChildren(...children) { this.children = children; }
  remove() { this.parent.children.splice(this.parent.children.indexOf(this), 1); }
  get firstChild() { return this.children[0]; }
  get lastChild() { return this.children.at(-1); }
  getBoundingClientRect() { return {width: 600, top: 0}; }
  scrollIntoView() {}
  addEventListener(type, fn) { this.events[type] = fn; }
  setAttribute(key, value) { this.attributes[key] = value; }
  querySelectorAll(selector) {
    return this.children.flatMap(child => [child, ...child.querySelectorAll(selector)])
      .filter(child => selector === "input" ? child.tagName === "input" :
        selector === "#btn-off, [data-action='run']" ? child.dataset.action === "run" :
        selector === "[data-i18n]" && child.dataset.i18n);
  }
  getContext() {
    return {scale() {}, clearRect() {}, beginPath() {}, moveTo() {}, lineTo() {},
      stroke() { strokes.push(this.strokeStyle); },
      fillRect() { fills.push(this.fillStyle); }, strokeRect() {},
      measureText(text) { return {width: text.length * 7}; }, setLineDash() {},
      fillText(text) { painted.push(text); fills.push(this.fillStyle); }};
  }
}
const ids = Object.fromEntries(["seq-tab", "list-tab", "res-0", "res-1", "conn-0", "conn-1",
  "btn-scan", "pick-0", "pick-1", "btn-test", "btn-off", "btn-lang", "chk-demo", "tab-seq", "tab-list", "result-dialog",
  "result-title", "result-text"].map(id => [id, new Node("div")]));
for (const i of [0, 1]) {
  const placeholder = new Node("option"); placeholder.dataset.i18n = "pick_instrument";
  ids[`pick-${i}`].appendChild(placeholder);
}
const document = global.document = {getElementById: id => ids[id], createElement: tag => new Node(tag),
  documentElement: {}, querySelectorAll(selector) {
    return [...(selector === "#btn-off, [data-action='run']" ? [ids["btn-off"]] : []),
      ...Object.values(ids).flatMap(node => node.querySelectorAll(selector))];
  }};
const meta = META, strings = STRINGS;
let lang = "zh", lanes = 8, listOk = false, scans = 0;
const api = {
  async strings() { return {lang, strings}; },
  async config() { return {resources: [], demo: true}; },
  async set_lang(value) { lang = value; },
  async selftest_report() {},
  async scan_instruments(demo) { assert.equal(demo, true); scans++; return {}; },
  async poll() { return events.splice(0); },
  async seq_meta() { return meta; },
  async list_meta() { return LIST_META; },
  async list_compile(rev) { return {rev, ok: listOk, lanes: [], segments: []}; },
  async list_draft(rev) { return {rev, preview: null}; },
  async seq_preview(rev) {
    return {rev, message: "", ticks: [0, 50], t_end: 100, time_axis: "axis", lanes:
      Array.from({length: lanes}, (_, i) => ({channel: i + 1, name: "rail", low: 0, high: 1,
        points: [[0, 0], [100, 1]], measured: [[0, 0], [100, 1]], delay: 1, top0: 2, top1: 3,
        delay_text: "delay marker", hold_text: "hold marker", levels_text: "levels"}))};
  },
};
global.window = {App: null, pywebview: {api}, devicePixelRatio: 1,
  addEventListener(type, fn) { listeners[type] = fn; },
  setTimeout(fn, ms) { timers.push({fn, ms}); return timers.length; }, clearTimeout() {}};
global.ResizeObserver = class {
  constructor(fn) { this.fn = fn; }
  observe(node) { observers.push({node, fn: this.fn}); }
};
global.getComputedStyle = () => ({fontFamily: "sans-serif"});
for (const file of [APP, LAYOUT, SOURCE, LIST]) vm.runInThisContext(fs.readFileSync(file, "utf8"));
const all = (root = ids["seq-tab"]) => [root, ...root.children.flatMap(child => all(child))];
async function timer(ms) {
  const index = timers.findLastIndex(item => item.ms === ms);
  assert(index >= 0);
  await timers.splice(index, 1)[0].fn();
}
(async () => {
  await listeners.pywebviewready();
  await timer(30);
  const colors = all().filter(n => n.type === "color");
  assert.deepEqual(colors.map(n => n.value), meta.palette);
  assert(fills.includes("#ffffff") && fills.includes("#5c5c5c") && fills.includes("#333333"));
  assert(strokes.includes("#d9d9d9") && strokes.includes("#333333"));
  for (const color of meta.palette) assert(strokes.includes(color));
  const light = ["#7a6a00", "#0068a8", "#b4367f", "#00785a", "#9a5b00", "#6a4bc4", "#b8401a", "#4a7a12"];
  const tokens = {"--plot-bg": "#000000", "--plot-grid": "#3a3a3a",
    "--plot-axis": "#8a8a8a", "--plot-text": "#d4d4d4"};
  meta.palette.forEach((color, i) => { tokens[`--ch${i + 1}`] = color.toUpperCase(); });
  global.getComputedStyle = () => ({fontFamily: "sans-serif", getPropertyValue: key => ` ${tokens[key] ?? ""} `});
  events.push(["theme", "dark"]); await timer(100);
  assert.deepEqual(colors.map(n => n.value), meta.palette);
  assert(fills.includes("#000000") && fills.includes("#8a8a8a") && fills.includes("#d4d4d4"));
  assert(strokes.includes("#3a3a3a") && strokes.includes("#d4d4d4"));
  colors[0].value = "#123456"; colors[0].events.input();
  assert.equal(colors[0].parent.parent.dataset.custom, "1");
  light.forEach((color, i) => { tokens[`--ch${i + 1}`] = color.toUpperCase(); });
  Object.assign(tokens, {"--plot-bg": "#ffffff", "--plot-grid": "#d9d9d9",
    "--plot-axis": "#5c5c5c", "--plot-text": "#333333"});
  fills.length = 0; strokes.length = 0;
  events.push(["theme", "light"]); await timer(100);
  assert.equal(colors[0].value, "#123456");
  assert.deepEqual(colors.slice(1).map(n => n.value), light.slice(1));
  assert(fills.includes("#ffffff") && fills.includes("#5c5c5c") && fills.includes("#333333"));
  assert(strokes.includes("#d9d9d9") && strokes.includes("#333333") && strokes.includes("#123456"));
  for (const color of light.slice(1)) assert(strokes.includes(color));
  await window.App.selectTab("list");
  fills.length = 0; strokes.length = 0;
  tokens["--plot-bg"] = "#000000";
  tokens["--ch2"] = "#56B4E9";
  events.push(["theme", "dark"]); await timer(100);
  assert.equal(colors[0].value, "#123456");
  assert.equal(colors[1].value, "#56b4e9");
  // List canvas also redraws on theme; SEQ redraw on return is asserted below
  await window.App.selectTab("seq");
  const chart = all().find(n => n.tagName === "canvas");
  observers.find(item => item.node === chart).fn();
  assert(fills.includes("#000000") && strokes.includes("#56b4e9"));
  global.getComputedStyle = () => ({fontFamily: "sans-serif"});
  const seqRun = all().find(n => n.dataset.action === "run");
  const listRun = all(ids["list-tab"]).find(n => n.dataset.action === "run");
  for (const ok of [false, true]) {
    listOk = ok;
    events.push(["measured", "list"]); await timer(100);
    await Promise.resolve();
    assert.equal(listRun.disabled, !ok);
    events.push(["busy", true]); await timer(100);
    for (const button of [seqRun, listRun, ids["btn-off"], ids["btn-test"], ids["btn-scan"]]) assert(button.disabled);
    await ids["btn-scan"].events.click(); assert.equal(scans, 0);
    events.push(["busy", false]); await timer(100);
    for (const button of [seqRun, ids["btn-off"], ids["btn-test"], ids["btn-scan"]]) assert(!button.disabled);
    assert.equal(listRun.disabled, !ok);
  }
  await ids["btn-scan"].events.click(); assert.equal(scans, 1);
  const address = "TCPIP0::<network>&::INSTR";
  ids["res-0"].value = "saved";
  const placeholder = ids["pick-0"].firstChild;
  const label = `N6705C <network>&  S/N serial  (${address})`;
  events.push(["scan", [[address, label], ["USB1", "USB1"]]]); await timer(100);
  assert.equal(ids["res-0"].value, "saved");
  for (const i of [0, 1]) {
    const pick = ids[`pick-${i}`];
    assert.equal(pick.children.length, 3);
    assert.equal(pick.children[1].textContent, label);
    assert.equal(pick.children[1].value, address);
    for (let repeat = 0; repeat < 2; repeat++) {
      pick.value = address; pick.events.change();
      assert.equal(ids[`res-${i}`].value, address); assert.equal(pick.value, "");
    }
    pick.events.change(); assert.equal(ids[`res-${i}`].value, address);
  }
  events.push(["scan", []]); await timer(100);
  assert.equal(ids["pick-0"].children.length, 1);
  assert.equal(ids["pick-0"].firstChild, placeholder);
  assert(!painted.includes("delay marker") && !painted.includes("hold marker"));
  const inputs = all().filter(n => n.tagName === "input" && n.type === "text");
  const name = inputs[0]; name.value = "typed sequence";
  lanes = 1; painted.length = 0;
  await ids["btn-lang"].events.click(); await timer(30);
  assert.equal(lang, "en");
  assert.equal(ids["pick-0"].attributes["aria-label"], `${strings.pick_instrument[1]} F1`);
  assert.equal(inputs[0], name); assert.equal(name.value, "typed sequence");
  assert(painted.includes("delay marker") && painted.includes("hold marker"));
  assert.equal(all().find(n => n.dataset.i18n === "run_sequence").textContent,
    strings.run_sequence[1]);
  await ids["btn-lang"].events.click(); await timer(30);
  assert.equal(lang, "zh"); assert.equal(name.value, "typed sequence");
  const capture = all().find(n => n.tagName === "label" &&
    n.children.some(c => c.dataset.i18n === "capture")).children[0];
  capture.checked = true;
  events.push(["kind", "E36441A"]); await timer(100);
  assert(capture.disabled && !capture.checked && ids["tab-list"].disabled);
  assert.equal(ids["tab-seq"].attributes["aria-selected"], "true");
  events.push(["kind", "N6705C"]); await timer(100);
  assert(!capture.disabled && !ids["tab-list"].disabled); // List tab enabled for N6705C
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
    web = Path(web_seq.__file__).parent / "web"
    from n6705c_seq import list_form

    script = script.replace("LIST_META", json.dumps(list_form.meta()))
    script = script.replace("META", json.dumps(_Api.seq_meta(None)))
    script = script.replace("STRINGS", json.dumps(i18n.STRINGS))
    script = script.replace("APP", json.dumps(str(web / "app.js")))
    script = script.replace("SOURCE", json.dumps(str(web / "seq.js")))
    script = script.replace("LAYOUT", json.dumps(str(web / "layout.js")))
    script = script.replace("LIST", json.dumps(str(web / "list.js")))
    completed = subprocess.run([node, "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert completed.returncode == 0, completed.stdout + completed.stderr



def test_scan_demo_takes_no_token(api, threads, monkeypatch):
    monkeypatch.setattr(api, "_reserve", lambda *args: pytest.fail("demo reserved a token"))
    assert api.scan_instruments(True) == {"info": i18n.tr("off_demo")}
    assert not threads and not _legacy_events(api)


@pytest.mark.parametrize("found", [[("USB1", "Keysight,N6705C,MY66102013,fw"), ("TCPIP1", "")], []])
def test_scan_success_empty_and_release(api, threads, monkeypatch, found):
    def scan():
        assert api._gate.state()[0] == "power"
        assert ["status", 0, i18n.tr("scanning")] in _legacy_events(api)
        return found

    monkeypatch.setattr(web_seq, "scan_resources", scan)
    assert api.scan_instruments(False) == {}
    assert not api._config_path.exists() and not api._window.calls
    threads.pop().run()
    events = _legacy_events(api)
    expected = [[address, web_seq._scan_label(address, idn)] for address, idn in found]
    assert ["scan", expected] in events
    assert (["result", "info", i18n.tr("scan_title"), i18n.tr("scan_none")] in events) is (not expected)
    assert events[-2:] == [["status", 0, ""], ["busy", False]]
    assert api._gate.state()[0] == "idle"


def test_scan_drops_same_instrument_listed_by_two_backends(api, threads, monkeypatch):
    idn = "Keysight,N6705C,MY65000515,E.02.09.3271"
    found = [("USB0::0x2A8D::0x0F02::MY65000515::INSTR", idn),
             ("USB0::10893::3842::MY65000515::0::INSTR", idn), ("TCPIP1", ""), ("TCPIP2", "")]
    monkeypatch.setattr(web_seq, "scan_resources", lambda: found)
    api.scan_instruments(False)
    threads.pop().run()
    shown = next(e[1] for e in _legacy_events(api) if e[0] == "scan")
    assert [a for a, _ in shown] == [found[0][0], "TCPIP1", "TCPIP2"]


def test_scan_failure_releases(api, threads, monkeypatch):
    def fail():
        raise RuntimeError("scan crashed")

    monkeypatch.setattr(web_seq, "scan_resources", fail)
    assert api.scan_instruments(False) == {}
    threads.pop().run()
    events = _legacy_events(api)
    assert ["result", "error", i18n.tr("scan_title"), i18n.tr("scan_failed", error="scan crashed")] in events
    assert not any(event[0] == "scan" for event in events)
    assert events[-2:] == [["status", 0, ""], ["busy", False]]
    assert api._gate.state()[0] == "idle"


@pytest.mark.parametrize("state", ["power", "analysis"])
def test_scan_busy_denied(api, threads, state):
    token = api._reserve("power") if state == "power" else None
    if state == "analysis":
        assert api._gate.enter(lambda: None)[1] is None
    else:
        assert token
    try:
        assert "error" in api.scan_instruments(False)
        assert not threads
    finally:
        api._release(token)


@pytest.mark.parametrize("idn,label", [
    ("Keysight,N6705C,MY66102013,fw", "N6705C  S/N MY66102013  (USB1)"),
    ("Keysight, N6705C , ,fw", "N6705C  (USB1)"),
    ("", "USB1"),
    ("malformed", "USB1"),
    ("Keysight,,serial,fw", "USB1"),
])
def test_scan_label(idn, label):
    assert web_seq._scan_label("USB1", idn) == label


def test_preview_warns_about_blank_current_limit(api):
    raw = _raw()
    raw[0]["limit"] = ""
    message = api.seq_preview(1, raw, False)["message"]
    assert i18n.tr("blank_limit_warning", names=raw[0]["name"]) in message

from dataclasses import replace

import pytest

from n6705c_seq import e36441a
from n6705c_seq.e36441a import (
    arm_commands, check, configure_commands, prepare_commands, restore_commands,
)
from n6705c_seq.plan import SeqRow

ROW = SeqRow(7, True, "rail", 0.125, 1, 5, 0.2, 0.3, 0.8, 2)


def test_trapezoid_command_order_and_local_channel():
    assert configure_commands(ROW, 2) == [
        "TRIG:SOUR BUS,(@2)",
        "TRIG:DEL 0.125,(@2)",
        "VOLT:SLEW:RIS 20,(@2)",
        "VOLT:SLEW:FALL 5,(@2)",
        "LIST:VOLT 5,1,(@2)",
        "LIST:DWEL 0.500,0.800,(@2)",
        "LIST:CURR 2,(@2)",
        "LIST:TOUT:BOST 0,(@2)",
        "LIST:TOUT:EOST 0,(@2)",
        "LIST:COUN 1,(@2)",
        "LIST:STEP AUTO,(@2)",
        "LIST:TERM:LAST ON,(@2)",
        "VOLT:MODE LIST,(@2)",
        "CURR:MODE FIX,(@2)",
    ]
    assert check(ROW) == ([], [])


def test_downward_first_edge_swaps_slew_directions():
    commands = configure_commands(replace(ROW, low_v=5, high_v=1), 1)
    assert commands[2:5] == [
        "VOLT:SLEW:RIS 5,(@1)", "VOLT:SLEW:FALL 20,(@1)", "LIST:VOLT 1,5,(@1)",
    ]


@pytest.mark.parametrize("changes, expected", [
    ({"high_v": 1}, ["INF", "INF"]),
    ({"rise": 0}, ["INF", "5"]),
    ({"fall": 0}, ["20", "INF"]),
])
def test_zero_delta_or_edge_time_uses_fastest_slew(changes, expected):
    commands = configure_commands(replace(ROW, **changes), 1)
    assert commands[2:4] == [
        f"VOLT:SLEW:RIS {expected[0]},(@1)", f"VOLT:SLEW:FALL {expected[1]},(@1)",
    ]


def test_hold_dc_is_one_point_and_keeps_last_value():
    commands = configure_commands(replace(ROW, current_limit=None), 4, hold_dc=True)
    assert commands[2:4] == [
        "VOLT:SLEW:RIS 20,(@4)", "VOLT:SLEW:FALL INF,(@4)",
    ]
    assert commands[4:7] == [
        "LIST:VOLT 5,(@4)", "LIST:DWEL 0.200,(@4)", "LIST:CURR 10.3,(@4)",
    ]
    assert "LIST:TERM:LAST ON,(@4)" in commands


def test_hold_dc_downward_ramp_uses_only_falling_slew():
    commands = configure_commands(replace(ROW, low_v=5, high_v=1), 1, hold_dc=True)
    assert commands[2:6] == [
        "VOLT:SLEW:RIS INF,(@1)", "VOLT:SLEW:FALL 20,(@1)",
        "LIST:VOLT 1,(@1)", "LIST:DWEL 0.200,(@1)",
    ]


def test_dwell_floor_and_millisecond_quantization():
    row = replace(ROW, delay=0.1236, rise=0.001, hold=0.002, fall=0.1236)
    commands = configure_commands(row, 1)
    assert commands[1] == "TRIG:DEL 0.124,(@1)"
    assert commands[5] == "LIST:DWEL 0.010,0.124,(@1)"
    assert configure_commands(replace(row, fall=0), 1)[5] == "LIST:DWEL 0.010,0.010,(@1)"


@pytest.mark.parametrize("hold_dc", [False, True])
def test_large_times_preserve_millisecond_resolution(hold_dc):
    row = replace(ROW, delay=1234.568, rise=1000.123, hold=0, fall=1000.123)
    commands = configure_commands(row, 1, hold_dc=hold_dc)
    assert commands[1] == "TRIG:DEL 1234.568,(@1)"
    expected = "1000.123" if hold_dc else "1000.123,1000.123"
    assert commands[5] == f"LIST:DWEL {expected},(@1)"


def test_prepare_sets_fast_slew_before_low_and_optional_current():
    assert prepare_commands(ROW, 3) == [
        "ABOR (@3)",
        "INIT:CONT OFF,(@3)",
        "VOLT:SLEW:RIS INF,(@3)",
        "VOLT:SLEW:FALL INF,(@3)",
        "CURR 2,(@3)",
        "VOLT 1,(@3)",
        "CURR:MODE FIX,(@3)",
        "VOLT:MODE FIX,(@3)",
        "OUTP ON,(@3)",
    ]
    assert not any(c.startswith("CURR ") for c in prepare_commands(replace(ROW, current_limit=None), 3))


def test_arm_and_restore():
    assert arm_commands([1, 3, 4]) == ["INIT (@1,3,4)"]
    assert restore_commands(2) == [
        "ABOR (@2)", "OUTP OFF,(@2)", "VOLT:SLEW:RIS INF,(@2)",
        "VOLT:SLEW:FALL INF,(@2)", "LIST:TERM:LAST OFF,(@2)", "VOLT:MODE FIX,(@2)",
    ]


@pytest.mark.parametrize("changes, message", [
    ({"low_v": -0.1}, "low_v"),
    ({"low_v": 32.01}, "low_v"),
    ({"high_v": -0.1}, "high_v"),
    ({"high_v": 32.01}, "high_v"),
    ({"current_limit": 0}, "current_limit"),
    ({"current_limit": -1}, "current_limit"),
    ({"current_limit": 10.01}, "current_limit"),
    ({"delay": 3600.0001}, "delay"),
    ({"rise": 3000}, "rise slew"),
    ({"fall": 3000}, "fall slew"),
    ({"rise": 1800, "hold": 1800.0001}, "rise+hold dwell"),
    ({"fall": 3600.0001}, "fall dwell"),
    ({"high_v": 32, "current_limit": 5.01}, "160 W"),
])
def test_check_errors(changes, message):
    errors, _ = check(replace(ROW, **changes))
    assert any(message in e for e in errors)


@pytest.mark.parametrize("changes, message", [
    ({"rise": 0.079}, "typical rising settling"),
    ({"fall": 0.499}, "no-load falling settling"),
    ({"rise": 0.001, "hold": 0.001}, "rise+hold dwell"),
    ({"fall": 0.009}, "fall dwell"),
    ({"rise": 0}, "rise is 0: fastest"),
    ({"fall": 0}, "fall is 0: fastest"),
    ({"delay": 0.1234}, "delay will be rounded"),
])
def test_check_warnings(changes, message):
    errors, warnings = check(replace(ROW, **changes))
    assert errors == []
    assert any(message in w for w in warnings)


def test_check_boundaries_and_no_limit():
    row = replace(ROW, low_v=0, high_v=32, current_limit=5, delay=3600, rise=0.08, fall=0.5)
    assert check(row) == ([], [])
    assert check(replace(row, current_limit=None)) == ([], [])
    assert check(replace(ROW, high_v=8.2, rise=3600, hold=0, fall=3600)) == ([], [])
    assert check(replace(ROW, high_v=1, rise=3600, hold=0, fall=3600)) == ([], [])
    assert check(replace(ROW, rise=0.01, hold=0, fall=0.01))[1] == [
        "rise is below 0.08 s (typical rising settling)",
        "fall is below 0.5 s (no-load falling settling)",
    ]


@pytest.mark.parametrize("fall", [4000, 0.499, 0.009, 0])
def test_hold_dc_check_ignores_fall(fall):
    assert check(replace(ROW, fall=fall), hold_dc=True) == ([], [])


def test_hold_dc_check_ignores_hold_for_dwell_limit_and_floor():
    assert check(replace(ROW, hold=4000), hold_dc=True) == ([], [])
    errors, warnings = check(replace(ROW, rise=0.001, hold=4000), hold_dc=True)
    assert errors == []
    assert warnings == [
        "rise is below 0.08 s (typical rising settling)",
        "rise dwell will be raised to 10 ms",
    ]


def test_hold_dc_check_still_validates_rise_dwell_limit():
    errors, warnings = check(replace(ROW, high_v=ROW.low_v, rise=4000), hold_dc=True)
    assert errors == ["rise dwell exceeds 3600 s"]
    assert warnings == []


class _FakeSession:
    _serial = 0

    def __init__(self):
        type(self)._serial += 1
        self.sent = []
        self.queries = []
        self.answers = {"*IDN?": f"Keysight,E36441A,MY{self._serial},1.0", "OUTP:COUP:CHAN?": "NONE",
                        "OUTP:PAIR?": "OFF"}

    def query(self, cmd):
        self.queries.append(cmd)
        answer = self.answers.get(cmd, "0")
        if isinstance(answer, Exception):
            raise answer
        return answer

    def write(self, cmd):
        self.sent.append(cmd)

    write_checked = write

    def check_errors(self, context=""):
        pass

    def read_errors(self):
        return []


def test_model_of():
    assert e36441a.model_of("Keysight Technologies,E36441A,MY1,1.0") == "E36441A"
    assert e36441a.model_of("garbage") == ""


def test_duplicate_resources_rejected_before_opening(monkeypatch):
    monkeypatch.setattr(e36441a, "_sessions", lambda *args: pytest.fail("opened resources"))
    with pytest.raises(e36441a.PlanRejected, match="duplicate resource"):
        e36441a.run_resources([" tcpip::a ", "TCPIP::A"], [ROW])


def test_duplicate_serials_rejected_before_any_writes():
    first, second = _FakeSession(), _FakeSession()
    first.answers["*IDN?"] = "Keysight,E36441A,my1,1.0"
    second.answers["*IDN?"] = "KEYSIGHT,E36441A,MY1,2.0"
    with pytest.raises(e36441a.PlanRejected, match="duplicate instrument"):
        e36441a.run_rows([first, second], [replace(ROW, channel=1)])
    assert first.sent == second.sent == []
    assert first.queries == second.queries == ["*IDN?"]


def test_run_rows_sequence_and_restore(monkeypatch):
    monkeypatch.setattr(e36441a.time, "sleep", lambda s: None)
    s = _FakeSession()
    row = SeqRow(2, True, "A", 0.0, 0.0, 3.3, 0.1, 0.1, 0.1)
    e36441a.run_rows([s], [row])
    i = s.sent.index("INIT (@2)")
    assert s.sent.index("*TRG") > i
    assert s.sent[-1] == "VOLT:MODE FIX,(@2)" and "OUTP OFF,(@2)" in s.sent


@pytest.mark.parametrize("trigger", ["CURR 2", "OUTP ON", "LIST:VOLT", "INIT (@"])
def test_stop_mid_setup_sends_nothing_further_and_restores(monkeypatch, trigger):
    import threading
    monkeypatch.setattr(e36441a.time, "sleep", lambda s: None)
    s = _FakeSession()
    stop = threading.Event()
    write = s.write

    def spy(cmd):
        write(cmd)
        if cmd.startswith(trigger):
            stop.set()
    s.write = s.write_checked = spy
    with pytest.raises(e36441a.PlanRejected, match="stopped"):
        e36441a.run_rows([s], [replace(ROW, channel=1)], stop=stop)
    rest = s.sent[next(i for i, c in enumerate(s.sent) if c.startswith(trigger)) + 1:]
    restore = rest.index("ABOR (@1)")  # everything after the stop until restore must be nothing
    assert rest[:restore] == []
    assert "OUTP OFF,(@1)" in rest[restore:]


def test_run_rows_hold_dc_leaves_on(monkeypatch):
    monkeypatch.setattr(e36441a.time, "sleep", lambda s: None)
    s = _FakeSession()
    e36441a.run_rows([s], [SeqRow(1, True, "A", 0.0, 0.0, 3.3, 0.1, 0.0, 0.0)], hold_dc=True)
    assert "OUTP OFF,(@1)" not in s.sent


def test_run_rows_rejects_before_output(monkeypatch):
    import pytest
    s = _FakeSession()
    with pytest.raises(Exception):
        e36441a.run_rows([s], [SeqRow(5, True, "A", 0.0, 0.0, 3.3, 0.1, 0.1, 0.1)])
    assert s.sent == []


@pytest.mark.parametrize("field", ["low_v", "high_v", "current_limit", "delay", "rise", "hold", "fall"])
@pytest.mark.parametrize("hold_dc", [False, True])
def test_negative_values_in_direct_rows_are_rejected(field, hold_dc):
    row = replace(ROW, channel=1, **{field: -0.1})
    assert any(field in error for error in check(row, hold_dc)[0])
    session = _FakeSession()
    with pytest.raises(e36441a.PlanRejected, match=field):
        e36441a.run_rows([session], [row], hold_dc=hold_dc)
    assert session.sent == []


@pytest.mark.parametrize("command, answer", [
    ("INIT:CONT? (@2)", "1"),
    ("OUTP:COUP:CHAN?", "1,2"),
    ("OUTP:TRAC?", "ON"),
    ("OUTP:PAIR?", "SER"),
    ("OUTP:PAIR?", "PAR"),
])
def test_pre_run_settings_reject_before_any_frame_is_configured(command, answer):
    first, second = _FakeSession(), _FakeSession()
    second.answers[command] = answer
    with pytest.raises(e36441a.PlanRejected) as exc:
        e36441a.run_rows([first, second], [replace(ROW, channel=1), replace(ROW, channel=6)])
    assert command in str(exc.value)
    assert first.sent == second.sent == []


@pytest.mark.parametrize("off", ["0", "OFF", " off\n", ' "off"\n'])
def test_check_settings_accepts_query_callable(off):
    session = _FakeSession()
    session.answers.update({"INIT:CONT? (@2)": off, "OUTP:TRAC?": off})
    session.answers.update({"OUTP:COUP:CHAN?": '"NONE"', "OUTP:PAIR?": '"OFF"'})
    e36441a.check_settings(session.query, [2])
    assert session.queries == ["OUTP? (@2)", "INIT:CONT? (@2)", "OUTP:COUP:CHAN?", "OUTP:TRAC?", "OUTP:PAIR?"]
    assert session.sent == []


def test_run_rows_rejects_mixed_models_before_settings():
    first, second = _FakeSession(), _FakeSession()
    second.answers["*IDN?"] = "Keysight,N6705C,MY2,1.0"
    with pytest.raises(e36441a.PlanRejected, match="mixed instrument models"):
        e36441a.run_rows([first, second], [replace(ROW, channel=1), replace(ROW, channel=5)])
    assert first.sent == second.sent == []
    assert first.queries == second.queries == ["*IDN?"]


def test_run_rows_rejects_all_n6705c_before_settings():
    sessions = [_FakeSession(), _FakeSession()]
    for session in sessions:
        session.answers["*IDN?"] = "Keysight,N6705C,MY2,1.0"
    with pytest.raises(e36441a.PlanRejected, match="requires E36441A"):
        e36441a.run_rows(sessions, [replace(ROW, channel=1), replace(ROW, channel=5)])
    for session in sessions:
        assert session.sent == []
        assert session.queries == ["*IDN?"]


@pytest.mark.parametrize("answer", ["1", "ON", "", TimeoutError("no reply")])
def test_restore_confirms_every_channel_even_when_one_fails(answer):
    session = _FakeSession()
    session.answers["OUTP? (@1)"] = answer
    with pytest.raises(e36441a.OutputsNotConfirmedOff, match="frame 2 CH1"):
        e36441a._restore([(session, 1), (session, 2)], [_FakeSession(), session])
    assert "OUTP OFF,(@2)" in session.sent
    assert session.queries == ["OUTP? (@1)", "OUTP? (@2)"]


def test_run_rows_reports_failed_shutdown(monkeypatch):
    monkeypatch.setattr(e36441a.time, "sleep", lambda s: None)
    session = _FakeSession()
    monkeypatch.setattr(e36441a, "fire_together", lambda actions:
                        session.answers.update({"OUTP? (@3)": "ON"}))
    with pytest.raises(e36441a.OutputsNotConfirmedOff, match="frame 2 CH3"):
        e36441a.run_rows([_FakeSession(), session], [replace(ROW, channel=7)])


@pytest.mark.parametrize("off", ["0", "ON"])
def test_run_failure_restores_and_reports_readback(monkeypatch, off):
    def fail():
        session.answers["OUTP? (@1)"] = off
        raise RuntimeError("trigger failed")

    monkeypatch.setattr(e36441a.time, "sleep", lambda s: None)
    session = _FakeSession()
    monkeypatch.setattr(e36441a, "fire_together", lambda actions: fail())
    error = RuntimeError if off == "0" else e36441a.OutputsNotConfirmedOff
    with pytest.raises(error, match="trigger failed"):
        e36441a.run_rows([session], [replace(ROW, channel=1)], hold_dc=True)
    assert "OUTP OFF,(@1)" in session.sent
    assert "OUTP? (@1)" in session.queries


@pytest.mark.parametrize("answer", ["OFF", "ON", TimeoutError("no reply")])
def test_off_resources_checks_all_channels_and_closes(monkeypatch, answer):
    session = _FakeSession()
    session.answers["OUTP? (@2)"] = answer
    closed = []
    monkeypatch.setattr(session, "close", lambda: closed.append(True), raising=False)
    monkeypatch.setattr(e36441a, "_sessions", lambda *args: [session])
    monkeypatch.setattr(e36441a, "Session", lambda transport: transport)
    if answer == "OFF":
        e36441a.off_resources(["fake"])
    else:
        with pytest.raises(e36441a.OutputsNotConfirmedOff, match="frame 1 CH2"):
            e36441a.off_resources(["fake"])
    assert session.queries == [f"OUTP? (@{ch})" for ch in range(1, 5)]
    assert closed == [True]


@pytest.mark.parametrize("mode", ["normal", "failure", "hold_dc"])
def test_rows_cleanup_callback_only_precedes_restore(monkeypatch, mode):
    events = []
    session = _FakeSession()
    def main(seconds):
        assert events == []
        if mode == "failure":
            raise RuntimeError("main failed")
    monkeypatch.setattr(e36441a.time, "sleep", main)
    write = session.write_checked
    def checked(command):
        assert events == []
        write(command)
    monkeypatch.setattr(session, "write_checked", checked)
    restore = e36441a._restore
    def cleanup(*args):
        assert events == ["callback"]
        events.append("restore")
        restore(*args)
    monkeypatch.setattr(e36441a, "_restore", cleanup)
    def run():
        e36441a.run_rows([session], [replace(ROW, channel=1)], hold_dc=mode == "hold_dc",
                        on_cleanup=lambda: events.append("callback"))
    if mode == "failure":
        with pytest.raises(RuntimeError, match="main failed"):
            run()
    else:
        run()
    assert events == ([] if mode == "hold_dc" else ["callback", "restore"])


@pytest.mark.parametrize("mode", ["normal", "failure", "hold_dc"])
def test_resources_callback_forwarded_and_precedes_close_loop(monkeypatch, mode):
    from types import SimpleNamespace

    events = []
    sessions = [_FakeSession(), _FakeSession()]
    transports = [SimpleNamespace(close=lambda i=i: events.append(f"close{i}")) for i in range(2)]
    monkeypatch.setattr(e36441a, "_sessions", lambda *a: transports)
    monkeypatch.setattr(e36441a, "Session", lambda t: sessions[transports.index(t)])
    def main(seconds):
        assert events == []
        if mode == "failure":
            raise RuntimeError("main failed")
    monkeypatch.setattr(e36441a.time, "sleep", main)
    restore = e36441a._restore
    def cleanup(*args):
        assert events == ["callback"]
        events.append("restore")
        restore(*args)
    monkeypatch.setattr(e36441a, "_restore", cleanup)
    def run():
        e36441a.run_resources(["a", "b"], [replace(ROW, channel=1)],
                             hold_dc=mode == "hold_dc", on_cleanup=lambda: events.append("callback"))
    if mode == "failure":
        with pytest.raises(RuntimeError, match="main failed"):
            run()
    else:
        run()
    expected = [] if mode == "hold_dc" else ["callback", "restore"]
    assert events == expected + ["callback", "close0", "close1"]


def test_every_transport_closed_even_if_one_close_fails(monkeypatch):
    from types import SimpleNamespace

    closed = []
    def close(i):
        closed.append(i)
        if i == 0:
            raise OSError("stuck")
    transports = [SimpleNamespace(close=lambda i=i: close(i)) for i in range(3)]
    monkeypatch.setattr(e36441a, "_sessions", lambda *a: transports)
    monkeypatch.setattr(e36441a, "Session", lambda t: _FakeSession())
    with pytest.raises(RuntimeError, match="could not close: frame 1 \\(stuck\\)"):
        e36441a.off_resources(["a", "b", "c"])
    assert closed == [0, 1, 2]
    # A run failure stays the reported error; the close failure rides along as a note.
    closed.clear()
    monkeypatch.setattr(e36441a, "run_rows", lambda *a, **k: (_ for _ in ()).throw(ValueError("boom")))
    with pytest.raises(ValueError, match="boom") as info:
        e36441a.run_resources(["a", "b", "c"], [ROW])
    assert closed == [0, 1, 2] and "frame 1 (stuck)" in info.value.__notes__[0]


def test_failing_cleanup_callback_never_skips_closes_or_restore(monkeypatch):
    from types import SimpleNamespace

    closed = []
    transports = [SimpleNamespace(close=lambda i=i: closed.append(i)) for i in range(2)]
    monkeypatch.setattr(e36441a, "_sessions", lambda *a: transports)
    monkeypatch.setattr(e36441a, "Session", lambda t: _FakeSession())
    def bad_callback():
        raise OSError("callback broke")
    # run failure: still the reported error, every transport closed, callback failure noted
    monkeypatch.setattr(e36441a, "run_rows", lambda *a, **k: (_ for _ in ()).throw(ValueError("boom")))
    with pytest.raises(ValueError, match="boom") as info:
        e36441a.run_resources(["a", "b"], [ROW], on_cleanup=bad_callback)
    assert closed == [0, 1] and "callback broke" in info.value.__notes__[0]
    # normal path: closes still run, then the callback failure is raised
    closed.clear()
    monkeypatch.setattr(e36441a, "run_rows", lambda *a, **k: None)
    with pytest.raises(OSError, match="callback broke"):
        e36441a.run_resources(["a", "b"], [ROW], on_cleanup=bad_callback)
    assert closed == [0, 1]


@pytest.mark.parametrize("fail_main", [False, True])
def test_run_rows_restores_even_if_cleanup_callback_fails(monkeypatch, fail_main):
    def sleep(seconds):
        if fail_main:
            raise RuntimeError("main failed")
    monkeypatch.setattr(e36441a.time, "sleep", sleep)
    session = _FakeSession()
    def bad_callback():
        raise OSError("callback broke")
    with pytest.raises(RuntimeError if fail_main else OSError):
        e36441a.run_rows([session], [replace(ROW, channel=1)], on_cleanup=bad_callback)
    assert "OUTP OFF,(@1)" in session.sent


@pytest.mark.parametrize("reply", ["1", "ON", "", "garbage", "0,0", TimeoutError("unreadable")])
def test_planned_output_must_be_confirmed_off_before_any_frame_writes(reply):
    first, second = _FakeSession(), _FakeSession()
    second.answers["OUTP? (@2)"] = reply
    with pytest.raises(e36441a.PlanRejected, match="CH2.*turn all planned outputs off"):
        e36441a.run_rows([first, second], [replace(ROW, channel=1), replace(ROW, channel=6)])
    assert first.sent == second.sent == []


def test_check_settings_ignores_unplanned_output_and_accepts_off():
    session = _FakeSession()
    session.answers.update({"OUTP? (@1)": "ON", "OUTP? (@2)": "OFF"})
    e36441a.check_settings(session.query, [2])
    assert "OUTP? (@1)" not in session.queries
    assert session.sent == []



def test_output_query_scpi_error_rejected_before_writes(monkeypatch):
    first, second = _FakeSession(), _FakeSession()
    def fail(command):
        if command.startswith("OUTP?"):
            raise RuntimeError("SCPI output query error")
    monkeypatch.setattr(second, "check_errors", fail)
    with pytest.raises(e36441a.PlanRejected, match="CH2.*SCPI output query error"):
        e36441a.run_rows([first, second], [replace(ROW, channel=1), replace(ROW, channel=6)])
    assert first.sent == second.sent == []


def test_restore_write_failure_is_a_warning_when_confirmed_off(monkeypatch):
    monkeypatch.setattr(e36441a.time, "sleep", lambda seconds: None)
    session = _FakeSession()
    write = session.write
    warnings = []

    def fail(command):
        if command.startswith("VOLT:SLEW:RIS INF"):
            raise OSError("restore write failed")
        write(command)

    monkeypatch.setattr(session, "write", fail)
    e36441a.run_rows([session], [replace(ROW, channel=1)], on_warning=warnings.append)

    assert session.sent[-1] == "VOLT:MODE FIX,(@1)"
    assert session.queries.count("OUTP? (@1)") == 2
    assert len(warnings) == 1 and "VOLT:SLEW:RIS" in warnings[0]


def test_restore_error_queue_is_reported(monkeypatch):
    monkeypatch.setattr(e36441a.time, "sleep", lambda seconds: None)
    session = _FakeSession()
    contexts = []
    warnings = []

    def check_errors(context=""):
        contexts.append(context)
        if context == "E36441A restore":
            raise RuntimeError("-222,Data out of range")

    monkeypatch.setattr(session, "check_errors", check_errors)
    e36441a.run_rows([session], [replace(ROW, channel=1), replace(ROW, channel=2)],
                     on_warning=warnings.append)

    assert contexts.count("E36441A restore") == 1
    assert len(warnings) == 1 and "-222" in warnings[0]


def test_restore_warning_does_not_replace_primary(monkeypatch):
    monkeypatch.setattr(e36441a.time, "sleep", lambda seconds: None)
    session = _FakeSession()
    write = session.write

    def fail_write(command):
        if command.startswith("VOLT:SLEW:RIS INF"):
            raise OSError("restore write failed")
        write(command)

    def fail_trigger(actions):
        raise RuntimeError("trigger failed")

    def fail_warning(text):
        raise OSError("on_warning failed")

    monkeypatch.setattr(session, "write", fail_write)
    monkeypatch.setattr(e36441a, "fire_together", fail_trigger)
    with pytest.raises(RuntimeError, match="trigger failed") as caught:
        e36441a.run_rows([session], [replace(ROW, channel=1)], on_warning=fail_warning)
    assert "on_warning failed" in " ".join(caught.value.__notes__)
    assert session.queries.count("OUTP? (@1)") == 2


def test_unconfirmed_off_message_includes_restore_errors(monkeypatch):
    monkeypatch.setattr(e36441a.time, "sleep", lambda seconds: None)
    session = _FakeSession()
    write = session.write

    def fail(command):
        if command.startswith("VOLT:SLEW:RIS INF"):
            raise OSError("restore write failed")
        write(command)

    monkeypatch.setattr(session, "write", fail)
    monkeypatch.setattr(e36441a, "fire_together", lambda actions:
                        session.answers.update({"OUTP? (@1)": "1"}))
    with pytest.raises(e36441a.OutputsNotConfirmedOff, match="VOLT:SLEW:RIS INF"):
        e36441a.run_rows([session], [replace(ROW, channel=1)])


@pytest.mark.parametrize("command", ["VOLT:SLEW:RIS INF,(@1)", "VOLT:MODE FIX,(@4)"])
def test_off_resources_restore_failure_warns_and_closes(monkeypatch, command):
    session = _FakeSession()
    write = session.write
    closed = []
    warnings = []

    def fail(value):
        if value == command:
            raise OSError("restore write failed")
        write(value)

    monkeypatch.setattr(session, "write", fail)
    monkeypatch.setattr(session, "close", lambda: closed.append(True), raising=False)
    monkeypatch.setattr(e36441a, "_sessions", lambda *args: [session])
    monkeypatch.setattr(e36441a, "Session", lambda transport: transport)
    e36441a.off_resources(["fake"], on_warning=warnings.append)

    assert len(warnings) == 1 and command in warnings[0]
    assert session.queries == [f"OUTP? (@{ch})" for ch in range(1, 5)]
    assert closed == [True]

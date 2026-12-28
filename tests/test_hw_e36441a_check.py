"""Pure sample analysis for the E36441A check, plus a fake-clock run of all checks."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

spec = importlib.util.spec_from_file_location(
    "hw_e36441a_check", Path(__file__).resolve().parents[1] / "scripts" / "hw_e36441a_check.py")
hw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hw)

LOW, HIGH, RISE, HOLD, DT = 2.0, 5.0, 0.2, 0.3, 0.01


def wave(t, slew=True, dwell=RISE + HOLD):
    """Ideal LIST 5,2 with symmetric slew (or a hard step when slew=False)."""
    r = RISE if slew else 1e-9
    if t < 0:
        return LOW
    if t < dwell:
        return LOW + (HIGH - LOW) * min(t / r, 1)
    return HIGH - (HIGH - LOW) * min((t - dwell) / r, 1)


def trapezoid(slew=True, dwell=RISE + HOLD, end=1.5):
    return [(i * DT, wave(i * DT, slew, dwell)) for i in range(int(end / DT))]


def test_rise_time_ramp_vs_step():
    assert hw.rise_time_10_90(trapezoid(), LOW, HIGH) == pytest.approx(0.8 * RISE, abs=1e-6)
    assert hw.rise_time_10_90(trapezoid(slew=False), LOW, HIGH) < DT
    assert hw.rise_time_10_90([(0, LOW), (1, LOW)], LOW, HIGH) is None


def test_flat_top_and_still():
    s = trapezoid()
    # 90% level: dwell - 0.8*RISE above it
    assert hw.flat_top_duration(s, LOW + 0.9 * (HIGH - LOW)) == pytest.approx(RISE + HOLD - 0.8 * RISE, abs=DT)
    assert hw.flat_top_duration([(0, 0), (1, 0)], 1) is None
    assert hw.still_at([(0, 2.01), (1, 1.98)], 2.0, 0.05)
    assert not hw.still_at([(0, 2.0), (1, 3.0)], 2.0, 0.05)


@pytest.mark.parametrize("dwell, kind", [(RISE + HOLD, "switch"), (RISE + RISE + HOLD, "settle")])
def test_classify_dwell(dwell, kind):
    s = trapezoid(dwell=dwell)
    tr = hw.rise_time_10_90(s, LOW, HIGH)
    dur = hw.flat_top_duration(s, LOW + 0.9 * (HIGH - LOW))
    assert hw.classify_dwell(dur, tr, RISE, HOLD, DT + hw.ABS_TOL)[0] == kind


class FakeSession:
    """Virtual-clock instrument: each MEAS:VOLT? advances 10 ms."""
    def __init__(self, mode):
        self.now, self.mode, self.t_init, self.t_trg = 0.0, mode, None, None

    def write(self, cmd):
        if cmd.startswith("INIT "):
            self.t_init = self.now
            if self.mode == "early":
                self.t_trg = self.now
        if cmd == "*TRG" and self.t_init is not None:
            self.t_trg = self.now

    write_checked = write

    def query_float(self, cmd):
        self.now += DT
        if self.t_trg is None:
            return LOW
        t = self.now - self.t_trg
        return wave(t, slew=self.mode != "step")

    def read_errors(self):
        return []


@pytest.mark.parametrize("mode, expect", [
    ("ideal", ("PASS", "PASS", "PASS")), ("early", ("FAIL", "PASS", "PASS")),
    ("step", ("PASS", "FAIL", "INCONCLUSIVE"))])
def test_checks_with_fake_clock(mode, expect, monkeypatch):
    s = FakeSession(mode)
    monkeypatch.setattr(hw, "time", SimpleNamespace(perf_counter=lambda: s.now, sleep=lambda x: None))
    args = SimpleNamespace(v_low=LOW, v_high=HIGH, rise=RISE, hold=HOLD, current=0.5)
    assert tuple(hw.CHECKS[n](s, 1, args, {}) for n in (1, 2, 3)) == expect


@pytest.fixture
def main_session(monkeypatch):
    class RecordingTransport:
        def __init__(self, resource):
            self._inst = SimpleNamespace(encoding=None)

    class RecordingSession:
        def __init__(self, transport):
            self.answers = {"*IDN?": "Keysight,E36441A,serial,version", "OUTP? (@1)": "0"}
            self.writes = []
            self.queries = []
            self.log = []
            self.error_batches = []
            self.closed = False

        def query(self, cmd):
            self.queries.append(cmd)
            self.log.append(cmd)
            answer = self.answers[cmd]
            if isinstance(answer, Exception):
                raise answer
            return answer

        def write(self, cmd):
            self.writes.append(cmd)
            self.log.append(cmd)

        write_checked = write

        def read_errors(self):
            self.log.append("read_errors")
            return self.error_batches.pop(0) if self.error_batches else []

        def close(self):
            self.closed = True

    session = RecordingSession(None)
    monkeypatch.setattr(hw, "VisaTransport", RecordingTransport)
    monkeypatch.setattr(hw, "Session", lambda transport: session)
    return session


def test_main_wrong_model_does_not_write(main_session):
    main_session.answers["*IDN?"] = "Keysight,N6705C,serial,version"

    assert hw.main(["--resource", "fake"]) == 2
    assert main_session.writes == []
    assert main_session.closed


def test_main_cancel_does_not_write(main_session, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: "n")

    assert hw.main(["--resource", "fake"]) == 1
    assert main_session.writes == []
    assert main_session.closed


def test_main_check_error_restores_and_closes(main_session, monkeypatch):
    def failing_check(session, ch, args, out):
        raise RuntimeError("check failed")

    monkeypatch.setitem(hw.CHECKS, 1, failing_check)

    with pytest.raises(RuntimeError, match="check failed"):
        hw.main(["--resource", "fake", "--yes", "--only", "1"])

    assert main_session.writes[0] == "*RST"
    assert "ABOR (@1)" in main_session.writes
    assert "OUTP OFF,(@1)" in main_session.writes
    assert "OUTP? (@1)" in main_session.queries
    assert main_session.closed


@pytest.mark.parametrize("answer", ["1", TimeoutError("no reply")])
def test_main_unconfirmed_off_returns_nonzero(main_session, monkeypatch, capsys, answer):
    main_session.answers["OUTP? (@1)"] = answer
    monkeypatch.setitem(hw.CHECKS, 1, lambda *args: "PASS")

    assert hw.main(["--resource", "fake", "--yes", "--only", "1"]) == 1
    assert "NOT confirmed off" in capsys.readouterr().err


def test_main_check_error_still_raises_and_warns(main_session, monkeypatch, capsys):
    def failing_check(*args):
        raise RuntimeError("check failed")

    main_session.answers["OUTP? (@1)"] = "1"
    monkeypatch.setitem(hw.CHECKS, 1, failing_check)

    with pytest.raises(RuntimeError, match="check failed"):
        hw.main(["--resource", "fake", "--yes", "--only", "1"])
    assert "NOT confirmed off" in capsys.readouterr().err
    assert main_session.closed


@pytest.mark.parametrize("argv", [
    ["--v-low", "nan"], ["--v-high", "inf"], ["--current", "nan"],
    ["--rise", "nan"], ["--rise", "inf"], ["--hold", "nan"], ["--hold", "inf"],
    ["--v-high", "32", "--current", "6"], ["--v-high", "16.1", "--current", "10"],
])
def test_bad_or_over_power_arguments_rejected_before_connecting(argv, monkeypatch):
    monkeypatch.setattr(hw, "VisaTransport", lambda *a: pytest.fail("must reject first"))
    with pytest.raises(SystemExit):
        hw.main(["--resource", "fake", "--yes", *argv])


def test_exactly_160_w_is_allowed(main_session, monkeypatch):
    monkeypatch.setitem(hw.CHECKS, 1, lambda *args: "PASS")
    assert hw.main(["--resource", "fake", "--yes", "--only", "1",
                    "--v-high", "16", "--current", "10"]) == 0


def test_rise_delay_probe_prints_reply_before_reset(main_session, monkeypatch, capsys):
    main_session.answers["OUTP:DEL:RISE? (@1)"] = "+5.00000E-01\n"
    monkeypatch.setitem(hw.CHECKS, 1, lambda *args: "PASS")

    assert hw.main(["--resource", "fake", "--yes", "--only", "1"]) == 0
    assert "OUTP:DEL:RISE? (@1) -> '+5.00000E-01'" in capsys.readouterr().out
    assert main_session.log.index("OUTP:DEL:RISE? (@1)") < main_session.log.index("*RST")
    assert not any("DEL" in c for c in main_session.writes)


def test_unsupported_rise_delay_probe_does_not_fail_and_drains_queue(main_session, monkeypatch, capsys):
    main_session.answers["OUTP:DEL:RISE? (@1)"] = TimeoutError("no reply")
    main_session.error_batches = [['-222,"stale"'], ['-113,"Undefined header"']]
    monkeypatch.setitem(hw.CHECKS, 1, lambda *args: "PASS")

    assert hw.main(["--resource", "fake", "--yes", "--only", "1"]) == 0
    output = capsys.readouterr().out
    assert "stale" in output and "no reply" in output and "-113" in output
    assert not main_session.error_batches
    log = main_session.log
    probe = log.index("OUTP:DEL:RISE? (@1)")
    assert log[probe - 1] == log[probe + 1] == "read_errors"


def test_unreadable_error_queue_during_probe_does_not_fail(main_session, monkeypatch, capsys):
    original = main_session.read_errors
    calls = []

    def read_errors():
        calls.append(None)
        if len(calls) <= 2:  # both reads belonging to the probe
            raise TimeoutError("queue unreadable")
        return original()

    monkeypatch.setattr(main_session, "read_errors", read_errors)
    monkeypatch.setitem(hw.CHECKS, 1, lambda *args: "PASS")

    assert hw.main(["--resource", "fake", "--yes", "--only", "1"]) == 0
    assert "queue unreadable" in capsys.readouterr().out

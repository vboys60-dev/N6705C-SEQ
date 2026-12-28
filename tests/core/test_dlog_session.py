"""DLOG trigger state and per-file retrieval cleanup, without hardware."""

from datetime import datetime
import os
from pathlib import Path
import signal
import tempfile
from threading import Thread

import pytest

from n6705c.core import dlog
from n6705c.core.dlog import DlogConfig, DlogSession, DlogState, VALID_DLOG_SOURCES
from n6705c.core.fake import FakeN6705C
from n6705c.core.instrument import N6705C
from n6705c.core.session import ErrorQueueError, ScpiError


def test_dlog_duration_accepts_99999_hours():
    assert dlog.DLOG_MAX_DURATION == 359_996_400.0
    DlogConfig(channels=[1], duration=359_996_400).validate()


def test_dlog_duration_rejects_one_second_over_99999_hours():
    with pytest.raises(ValueError, match="duration"):
        DlogConfig(channels=[1], duration=359_996_401).validate()


@pytest.mark.parametrize(
    "parameter",
    ["period", "duration", "offset_percent", "trigger_level", "voltage_range", "current_range"],
)
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_dlog_config_rejects_nonfinite_numbers(parameter, value):
    with pytest.raises(ValueError, match=parameter):
        DlogConfig(channels=[1], **{parameter: value}).validate()


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_dlog_config_rejects_nonfinite_channels(value):
    with pytest.raises(ValueError, match="channels"):
        DlogConfig(channels=[value]).validate()


@pytest.mark.parametrize("channels", [[1, 1], (1, 1)])
def test_dlog_config_rejects_duplicate_channels(channels):
    with pytest.raises(ValueError, match="duplicate channels"):
        DlogConfig(channels=channels).validate()


def test_dlog_config_accepts_finite_numbers_and_keeps_channel_order():
    config = DlogConfig(
        channels=[2, 1], period=0.1, duration=1, offset_percent=50,
        trigger_level=-0.5, voltage_range=20, current_range=1,
    )
    config.validate()
    assert config.channels == [2, 1]


class DownloadFaultTransport:
    """Delegate to the shared fake; inject download failures only here."""

    def __init__(self):
        self.fake = FakeN6705C()
        self.fail_suffix = None
        self.error_suffix = None

    def __getattr__(self, name):
        return getattr(self.fake, name)

    def query_binary(self, command):
        if self.fail_suffix and command.endswith(self.fail_suffix + '"'):
            raise OSError("injected download failure")
        if self.error_suffix and command.endswith(self.error_suffix + '"'):
            self.fake.command_log.append(command)
            self.fake.errors.append((-256, "File name not found"))
            return b"#10"
        return self.fake.query_binary(command)


@pytest.fixture
def instrument():
    transport = DownloadFaultTransport()
    inst = N6705C.from_transport(transport)
    yield inst, transport
    inst.close()


@pytest.mark.parametrize("source", [s for s in VALID_DLOG_SOURCES if s not in ("BUS", "IMM")])
def test_external_sources_stay_armed_without_trigger_time(instrument, monkeypatch, source):
    inst, transport = instrument
    now = [100.0]
    monkeypatch.setattr(dlog.time, "monotonic", lambda: now[0])
    session = DlogSession(inst, DlogConfig(channels=[1], trigger_source=source, duration=1))

    session.start()

    assert session.state is DlogState.ARMED
    assert session.trigger_time_utc == ""
    assert session.elapsed == 0
    now[0] += 100
    assert session.elapsed == 0
    assert session.progress == 0
    assert not session.is_complete
    assert session.state is DlogState.ARMED
    assert 'INIT:DLOG "internal:\\session.dlog"' in transport.fake.command_log
    assert "TRIG:DLOG" not in transport.fake.command_log


@pytest.mark.parametrize("source", ["BUS", "IMM", " bus ", " imm "])
def test_bus_and_immediate_sources_run_after_successful_trigger(instrument, monkeypatch, source):
    inst, transport = instrument
    now = [100.0]
    monkeypatch.setattr(dlog.time, "monotonic", lambda: now[0])
    session = DlogSession(inst, DlogConfig(channels=[1], trigger_source=source, duration=1))

    session.start()

    assert session.state is DlogState.RUNNING
    assert datetime.fromisoformat(session.trigger_time_utc).utcoffset().total_seconds() == 0
    commands = transport.fake.command_log
    init_index = commands.index('INIT:DLOG "internal:\\session.dlog"')
    assert commands[init_index + 1] == "SYST:ERR?"
    if source.strip().upper() == "BUS":
        assert commands[init_index + 2:init_index + 4] == ["TRIG:DLOG", "SYST:ERR?"]
    else:
        assert "TRIG:DLOG" not in commands
    now[0] += 0.25
    assert session.elapsed == pytest.approx(0.25)
    assert not session.is_complete
    now[0] += 1
    assert session.is_complete
    assert session.state is DlogState.COMPLETE


def test_rearming_external_source_clears_previous_trigger_time(instrument, monkeypatch):
    inst, _ = instrument
    monkeypatch.setattr(dlog.time, "monotonic", lambda: 100.0)
    session = DlogSession(inst, DlogConfig(channels=[1]))
    session.start()
    session.abort()
    session.config.trigger_source = "EXT"
    session.configure()

    session.start()

    assert session.state is DlogState.ARMED
    assert session.trigger_time_utc == ""
    assert session.elapsed == 0
    assert not session.is_complete


@pytest.mark.parametrize("context", ["INIT:DLOG", "TRIG:DLOG"])
def test_failed_init_or_bus_trigger_does_not_mark_running(instrument, monkeypatch, context):
    inst, transport = instrument
    check_errors = inst.session.check_errors

    def failing_check(current=""):
        check_errors(current)
        if current == context:
            raise RuntimeError("injected trigger error")

    monkeypatch.setattr(inst.session, "check_errors", failing_check)
    session = DlogSession(inst, DlogConfig(channels=[1]))

    with pytest.raises(RuntimeError, match="injected trigger error"):
        session.start()

    assert session.state is (DlogState.CONFIGURED if context == "INIT:DLOG" else DlogState.ARMED)
    assert session.trigger_time_utc == ""
    assert session.elapsed == 0
    assert not session.is_complete
    if context == "INIT:DLOG":
        assert "TRIG:DLOG" not in transport.fake.command_log


@pytest.fixture
def wait_timeout():
    """Fail a regressed wait loop instead of hanging the test suite."""
    if not hasattr(signal, "SIGALRM"):
        pytest.skip("SIGALRM is unavailable on this platform")
    def timed_out(signum, frame):
        pytest.fail("DlogSession.wait() did not return within 5 seconds")

    previous_handler = signal.signal(signal.SIGALRM, timed_out)
    previous_timer = signal.setitimer(signal.ITIMER_REAL, 5)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)
        signal.setitimer(signal.ITIMER_REAL, *previous_timer)


@pytest.mark.parametrize("source", [s for s in VALID_DLOG_SOURCES if s not in ("BUS", "IMM")])
def test_wait_armed_returns_false_without_sleep(instrument, monkeypatch, wait_timeout, source):
    inst, _ = instrument
    session = DlogSession(inst, DlogConfig(channels=[1], trigger_source=source))
    session.start()

    def unexpected_sleep(seconds):
        pytest.fail("an armed session must return without sleeping")

    monkeypatch.setattr(dlog.time, "sleep", unexpected_sleep)

    assert session.wait() is False
    assert session.state is DlogState.ARMED


@pytest.mark.parametrize("state", [DlogState.IDLE, DlogState.CONFIGURED, DlogState.ABORTED])
def test_wait_inactive_returns_false_without_sleep(instrument, monkeypatch, wait_timeout, state):
    inst, _ = instrument
    session = DlogSession(inst, DlogConfig(channels=[1]))
    if state is DlogState.CONFIGURED:
        session.configure()
    elif state is DlogState.ABORTED:
        session.start()
        session.abort()

    def unexpected_sleep(seconds):
        pytest.fail("an inactive session must return without sleeping")

    monkeypatch.setattr(dlog.time, "sleep", unexpected_sleep)

    assert session.wait() is False
    assert session.state is state


@pytest.mark.parametrize("source", ["BUS", "IMM"])
def test_wait_running_completes_with_margin(instrument, monkeypatch, wait_timeout, source):
    inst, _ = instrument
    now = [100.0]
    sleeps = []
    monkeypatch.setattr(dlog.time, "monotonic", lambda: now[0])
    session = DlogSession(inst, DlogConfig(channels=[1], trigger_source=source, duration=1))
    session.start()

    def advance_clock(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(dlog.time, "sleep", advance_clock)

    assert session.wait(poll=0.4, margin=0.1) is True
    assert session.state is DlogState.COMPLETE
    assert sleeps == pytest.approx([0.4, 0.4, 0.2, 0.1])


def test_wait_already_complete_still_sleeps_margin(instrument, monkeypatch, wait_timeout):
    inst, _ = instrument
    now = [100.0]
    sleeps = []
    monkeypatch.setattr(dlog.time, "monotonic", lambda: now[0])
    session = DlogSession(inst, DlogConfig(channels=[1], duration=1))
    session.start()
    now[0] += 1
    assert session.is_complete
    monkeypatch.setattr(dlog.time, "sleep", sleeps.append)

    assert session.wait(margin=0.1) is True
    assert sleeps == [0.1]


def test_wait_aborted_by_another_thread_returns_false(instrument, monkeypatch, wait_timeout):
    inst, transport = instrument
    monkeypatch.setattr(dlog.time, "monotonic", lambda: 100.0)
    session = DlogSession(inst, DlogConfig(channels=[1], trigger_source="IMM"))
    session.start()
    sleeps = []

    def abort_during_sleep(seconds):
        sleeps.append(seconds)
        assert session.state is DlogState.RUNNING
        worker = Thread(target=session.abort, daemon=True)
        worker.start()
        worker.join(timeout=1)
        assert not worker.is_alive()

    monkeypatch.setattr(dlog.time, "sleep", abort_during_sleep)

    assert session.wait(poll=0.25, margin=0.1) is False
    assert session.state is DlogState.ABORTED
    assert "ABOR:DLOG" in transport.fake.command_log
    assert sleeps == [0.25]


@pytest.fixture
def recorded(instrument):
    inst, transport = instrument
    session = DlogSession(inst, DlogConfig(channels=[1]))
    session.start()
    session.abort()
    return session, transport


@pytest.mark.parametrize("cleanup", [True, False])
def test_retrieve_both_files_successfully(recorded, tmp_path, cleanup):
    session, transport = recorded

    results = session.retrieve(tmp_path, cleanup=cleanup)

    remote_dlog = session.config.filename
    remote_csv = remote_dlog[:-5] + ".csv"
    assert set(results) == {"csv", "dlog"}
    assert results == {"csv": tmp_path / "session.csv", "dlog": tmp_path / "session.dlog"}
    assert all(path.read_bytes() for path in results.values())
    deletes = [cmd for cmd in transport.fake.command_log if cmd.startswith("MMEM:DEL ")]
    assert deletes == ([f'MMEM:DEL "{remote_csv}"', f'MMEM:DEL "{remote_dlog}"'] if cleanup else [])
    assert (remote_dlog in transport.fake.files) is (not cleanup)
    assert (remote_csv in transport.fake.files) is (not cleanup)


@pytest.mark.parametrize("cleanup", [True, False])
def test_failed_dlog_download_preserves_remote_dlog(recorded, tmp_path, caplog, cleanup):
    session, transport = recorded
    transport.fail_suffix = ".dlog"

    results = session.retrieve(tmp_path, cleanup=cleanup)

    assert results == {"csv": tmp_path / "session.csv"}
    assert results["csv"].read_bytes()
    assert session.config.filename in transport.fake.files
    assert (session.config.filename[:-5] + ".csv" in transport.fake.files) is (not cleanup)
    assert "injected download failure" in caplog.text


def test_failed_csv_download_does_not_delete_either_file(recorded, tmp_path):
    session, transport = recorded
    transport.fail_suffix = ".csv"

    with pytest.raises(OSError, match="injected download failure"):
        session.retrieve(tmp_path)

    assert session.config.filename in transport.fake.files
    assert session.config.filename[:-5] + ".csv" in transport.fake.files
    assert not any(cmd.startswith("MMEM:DEL ") for cmd in transport.fake.command_log)


@pytest.mark.parametrize("existing", [False, True])
def test_transfer_empty_block_with_scpi_error_preserves_local_and_remote_files(
    recorded, tmp_path, monkeypatch, existing
):
    session, transport = recorded
    transport.error_suffix = ".dlog"
    destination = tmp_path / "session.dlog"
    if existing:
        destination.write_bytes(b"previous download")
    decoded = []
    parse = dlog.parse_definite_block

    def record_decode(raw):
        decoded.append(raw)
        return parse(raw)

    monkeypatch.setattr(dlog, "parse_definite_block", record_decode)
    with pytest.raises(ScpiError, match="-256") as caught:
        session.transfer(session.config.filename, destination)

    assert caught.value.command == f'MMEM:DATA? "{session.config.filename}"'
    assert decoded == []
    assert list(tmp_path.iterdir()) == ([destination] if existing else [])
    if existing:
        assert destination.read_bytes() == b"previous download"
    assert session.config.filename in transport.fake.files
    assert not any(cmd.startswith("MMEM:DEL ") for cmd in transport.fake.command_log)


@pytest.mark.parametrize("suffix", [".csv", ".dlog"])
def test_retrieve_scpi_download_error_does_not_delete_failed_file(
    recorded, tmp_path, caplog, suffix
):
    session, transport = recorded
    transport.error_suffix = suffix

    if suffix == ".csv":
        with pytest.raises(ScpiError, match="-256"):
            session.retrieve(tmp_path)
        assert not list(tmp_path.iterdir())
    else:
        assert session.retrieve(tmp_path) == {"csv": tmp_path / "session.csv"}
        assert not (tmp_path / "session.dlog").exists()
        assert "-256" in caplog.text

    remote_dlog = session.config.filename
    remote_csv = remote_dlog[:-5] + ".csv"
    assert remote_dlog in transport.fake.files
    assert (remote_csv in transport.fake.files) is (suffix == ".csv")
    deletes = [cmd for cmd in transport.fake.command_log if cmd.startswith("MMEM:DEL ")]
    assert deletes == ([] if suffix == ".csv" else [f'MMEM:DEL "{remote_csv}"'])


def test_transfer_error_queue_failure_preserves_remote_file(recorded, tmp_path, monkeypatch):
    session, transport = recorded

    def unreadable_errors():
        raise ErrorQueueError("malformed error queue", errors=[], response="garbled")

    monkeypatch.setattr(session.instrument.session, "read_errors", unreadable_errors)
    with pytest.raises(ErrorQueueError, match="malformed error queue"):
        session.transfer(session.config.filename, tmp_path / "session.dlog")

    assert not list(tmp_path.iterdir())
    assert session.config.filename in transport.fake.files
    assert not any(cmd.startswith("MMEM:DEL ") for cmd in transport.fake.command_log)


def test_transfer_replaces_destination_from_closed_temporary_file(
    recorded, tmp_path, monkeypatch
):
    session, transport = recorded
    destination = tmp_path / "downloads" / "session.dlog"
    destination.parent.mkdir()
    destination.write_bytes(b"previous download")
    payload = transport.fake.files[session.config.filename]
    replace = os.replace
    temporary_file = tempfile.NamedTemporaryFile
    handles = []
    replacements = []

    def record_temporary_file(*args, **kwargs):
        handle = temporary_file(*args, **kwargs)
        handles.append(handle)
        return handle

    def checked_replace(source, target):
        source = Path(source)
        assert len(handles) == 1 and handles[0].closed
        assert source != destination
        assert source.parent == destination.parent
        assert source.read_bytes() == payload
        assert destination.read_bytes() == b"previous download"
        replacements.append(source)
        replace(source, target)

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", record_temporary_file)
    monkeypatch.setattr(os, "replace", checked_replace)

    assert session.transfer(session.config.filename, destination) == destination
    assert len(replacements) == 1
    assert destination.read_bytes() == payload
    assert list(destination.parent.iterdir()) == [destination]
    commands = transport.fake.command_log
    query_index = commands.index(f'MMEM:DATA? "{session.config.filename}"')
    assert commands[query_index + 1] == "SYST:ERR?"


@pytest.mark.parametrize("suffix", [".csv", ".dlog"])
def test_replace_failure_preserves_target_and_remote_file(
    recorded, tmp_path, monkeypatch, suffix
):
    session, transport = recorded
    destination = tmp_path / ("session" + suffix)
    destination.write_bytes(b"previous download")
    replace = os.replace

    def failing_replace(source, target):
        if Path(target) == destination:
            assert Path(source).parent == tmp_path
            raise OSError("injected replace failure")
        replace(source, target)

    monkeypatch.setattr(os, "replace", failing_replace)
    if suffix == ".csv":
        with pytest.raises(OSError, match="injected replace failure"):
            session.retrieve(tmp_path)
    else:
        assert session.retrieve(tmp_path) == {"csv": tmp_path / "session.csv"}

    assert destination.read_bytes() == b"previous download"
    assert sorted(path.name for path in tmp_path.iterdir()) == (
        ["session.csv"] if suffix == ".csv" else ["session.csv", "session.dlog"]
    )
    assert session.config.filename in transport.fake.files
    assert (session.config.filename[:-5] + ".csv" in transport.fake.files) is (suffix == ".csv")


@pytest.mark.parametrize("raw_download_fails", [True, False])
def test_retrieve_cleans_downloaded_files_when_error_queue_fails(
    recorded, tmp_path, monkeypatch, caplog, raw_download_fails
):
    session, transport = recorded
    if raw_download_fails:
        transport.fail_suffix = ".dlog"
    read_errors = session.instrument.session.read_errors
    failed_reads = []

    def fail_cleanup_reads():
        # Export and downloads must check errors normally; fail only during deletion.
        if transport.fake.command_log[-1].startswith("MMEM:DEL "):
            failed_reads.append(True)
            raise ErrorQueueError("malformed error queue", errors=[], response="garbled")
        return read_errors()

    monkeypatch.setattr(session.instrument.session, "read_errors", fail_cleanup_reads)
    caplog.set_level("DEBUG", logger="n6705c.core.dlog")

    results = session.retrieve(tmp_path)

    remote_dlog = session.config.filename
    remote_csv = remote_dlog[:-5] + ".csv"
    expected = {"csv": tmp_path / "session.csv"}
    if not raw_download_fails:
        expected["dlog"] = tmp_path / "session.dlog"
    assert results == expected
    assert all(path.read_bytes() for path in results.values())
    assert remote_csv not in transport.fake.files
    assert (remote_dlog in transport.fake.files) is raw_download_fails
    assert [cmd for cmd in transport.fake.command_log if cmd.startswith("MMEM:DEL ")] == (
        [f'MMEM:DEL "{remote_csv}"']
        + ([] if raw_download_fails else [f'MMEM:DEL "{remote_dlog}"'])
    )
    assert len(failed_reads) == (1 if raw_download_fails else 2)
    assert "malformed error queue" in caplog.text
    if raw_download_fails:
        assert "injected download failure" in caplog.text


@pytest.mark.parametrize("suffix", [".csv", ".dlog"])
@pytest.mark.parametrize("failure", ["write", "close"])
@pytest.mark.parametrize("existing", [False, True])
def test_local_copy_failure_preserves_remote_file(
    recorded, tmp_path, monkeypatch, suffix, failure, existing
):
    session, transport = recorded
    destination = tmp_path / ("session" + suffix)
    if existing:
        destination.write_bytes(b"previous download")
    original_open = Path.open
    original_temporary_file = tempfile.NamedTemporaryFile
    temporary_files = []

    class FailingFile:
        def __init__(self, handle):
            self.handle = handle
            self.name = handle.name

        def __enter__(self):
            self.handle.__enter__()
            return self

        def write(self, data):
            if failure == "write":
                self.handle.write(data[:1])
                raise OSError("injected local write failure")
            return self.handle.write(data)

        def __exit__(self, *exc_info):
            self.handle.__exit__(*exc_info)
            if failure == "close":
                raise OSError("injected local close failure")

    def failing_open(path, mode="r", *args, **kwargs):
        handle = original_open(path, mode, *args, **kwargs)
        if path == destination and mode == "wb":
            return FailingFile(handle)
        return handle

    def failing_temporary_file(*args, **kwargs):
        handle = original_temporary_file(*args, **kwargs)
        path = Path(handle.name)
        if path.name.startswith(f".{destination.name}."):
            temporary_files.append(path)
            return FailingFile(handle)
        return handle

    monkeypatch.setattr(Path, "open", failing_open)
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", failing_temporary_file)
    if suffix == ".csv":
        with pytest.raises(OSError, match=f"injected local {failure} failure"):
            session.retrieve(tmp_path)
    else:
        assert session.retrieve(tmp_path) == {"csv": tmp_path / "session.csv"}

    assert session.config.filename in transport.fake.files
    assert (session.config.filename[:-5] + ".csv" in transport.fake.files) is (suffix == ".csv")
    assert len(temporary_files) == 1
    assert not temporary_files[0].exists()
    assert destination.exists() is existing
    if existing:
        assert destination.read_bytes() == b"previous download"
    expected = {destination} if existing else set()
    if suffix == ".dlog":
        expected.add(tmp_path / "session.csv")
    assert set(tmp_path.iterdir()) == expected

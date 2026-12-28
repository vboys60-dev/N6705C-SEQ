import pytest
from n6705c.core.group import InstrumentGroup
from n6705c_seq.execute import DEMO_SLOTS, run_plan
from n6705c_seq.plan import SeqRow


def demo(frames):
    return InstrumentGroup.demo(frames=frames, slots=DEMO_SLOTS)


def row(ch, delay=0.001, high=1.0, limit=None, enabled=True):
    return SeqRow(ch, enabled, f"CH{ch}", delay, 0.0, high, 0.002, 0.01, 0.002, limit)


def sent(instrument):
    return [h.text for h in instrument.session.history if h.direction == "->"]


@pytest.mark.parametrize("model", ["N6791A", "N6792A"])
@pytest.mark.parametrize("channel", [1, 2, 5, 6])
@pytest.mark.parametrize("entry", ["seq", "list"])
def test_load_modules_rejected_but_other_supply_channels_can_run(model, channel, entry):
    from n6705c.core.arb import ArbSpec, ConstantDwellArb
    from n6705c.core.function import ChannelFunction
    from n6705c_seq.execute import PlanRejected, run_functions

    group = InstrumentGroup.demo(frames=2, slots=(model, "N6781A"))
    before = [sent(inst) for inst in group.instruments]
    # The fake does not implement SMU CURR:LIM; exercise current writes only
    # on the rejected load plan, and run the supply with no explicit limit.
    limit = 0.5 if channel in (1, 5) else None

    def run():
        if entry == "seq":
            return run_plan(group, [row(channel, limit=limit)])
        return run_functions(group, [ChannelFunction(
            channel=channel, voltage=0.0, current=limit or 0.0,
            output_on=True, arb_enabled=True,
            spec=ArbSpec(channel=channel, waveform=ConstantDwellArb(
                levels=[0.0, 0.5, 1.0], dwell=0.001024,
            )),
        )])

    if channel in (1, 5):
        with pytest.raises(PlanRejected) as rejected:
            run()
        assert f"CH{channel}" in str(rejected.value)
        assert model in str(rejected.value)
        assert "electronic-load modules cannot be used as supply channels" in str(rejected.value)
        # Validation must finish before coupling queries or any SCPI writes.
        assert [sent(inst) for inst in group.instruments] == before
    else:
        runner = run()
        assert not runner.is_running
        inst, local = group.instrument_for(channel)
        commands = sent(inst)
        assert f"OUTP ON,(@{local})" in commands
        assert f"INIT:TRAN (@{local})" in commands


def test_load_check_uses_global_channel_numbers():
    from n6705c_seq.execute import PlanRejected

    group = InstrumentGroup.demo(frames=2, slots=("N6781A", "N6781A"))
    group.capabilities[5].model = "N6791A"  # only global CH5 is a load
    before = [sent(inst) for inst in group.instruments]
    with pytest.raises(PlanRejected) as rejected:
        run_plan(group, [row(5)])
    assert "CH5" in str(rejected.value)
    assert [sent(inst) for inst in group.instruments] == before
    assert not run_plan(group, [row(1)]).is_running


def test_missing_global_capability_does_not_reject_supply_channel():
    group = InstrumentGroup.demo(frames=2, slots=("N6791A", "N6781A"))
    del group.capabilities[6]
    runner = run_plan(group, [row(6)])
    assert not runner.is_running
    assert "INIT:TRAN (@2)" in sent(group.instruments[1])


@pytest.mark.parametrize("reply", [' "(@1,2)" ', "1,2", "invalid", TimeoutError("no coupling reply")])
def test_unsafe_or_unreadable_coupling_rejected_without_writes(monkeypatch, reply):
    from n6705c_seq import execute

    group = demo(1)
    inst = group.instruments[0]
    query = inst.session.query
    def answer(command):
        if command == "OUTP:COUP:CHAN?":
            if isinstance(reply, Exception):
                raise reply
            return reply
        return query(command)
    monkeypatch.setattr(inst.session, "query", answer)
    before = len(sent(inst))
    with pytest.raises(execute.PlanRejected, match="frame 1"):
        run_plan(group, [row(1, limit=0.5)])
    assert not any(c.startswith(("VOLT ", "CURR", "OUTP ON", "OUTP OFF")) for c in sent(inst)[before:])


@pytest.mark.parametrize("reply", ["(@1,2)", ' " NONE " ', "", "0", "(@0,1,2)", "(@3,4)"])
def test_coupling_accepts_complete_or_disjoint_plan_and_checks_only_used_frame(monkeypatch, reply):
    from n6705c_seq import execute
    from n6705c_seq.plan import to_functions

    group = demo(2)
    checked = []
    monkeypatch.setattr(group.instruments[0].session, "query", lambda command: reply)
    monkeypatch.setattr(group.instruments[0].session, "check_errors", checked.append)
    monkeypatch.setattr(group.instruments[1].session, "query", lambda command: pytest.fail("unused frame queried"))
    execute._check_coupling(group, to_functions([row(1), row(2)]))
    assert checked == ["OUTP:COUP:CHAN?"]


def test_coupling_scpi_error_rejected_before_writes(monkeypatch):
    from n6705c_seq import execute

    group = demo(1)
    inst = group.instruments[0]
    check = inst.session.check_errors
    def errors(command=""):
        if command == "OUTP:COUP:CHAN?":
            raise RuntimeError("SCPI coupling error")
        return check(command)
    monkeypatch.setattr(inst.session, "check_errors", errors)
    before = len(sent(inst))
    with pytest.raises(execute.PlanRejected, match="SCPI coupling error"):
        run_plan(group, [row(1)])
    assert not any(c.startswith(("VOLT ", "CURR", "OUTP ON")) for c in sent(inst)[before:])


@pytest.mark.parametrize("resources", [[" tcpip::a ", "TCPIP::A"], ["a", "b", "c", "d", "e"]])
def test_invalid_resources_rejected_before_connecting(monkeypatch, resources):
    from n6705c_seq import execute

    monkeypatch.setattr(execute, "VisaTransport", lambda *a, **k: pytest.fail("opened a resource"))
    with pytest.raises(execute.PlanRejected):
        execute.connect_group(resources)


@pytest.mark.parametrize("failure", ["identity", "group"])
def test_connect_group_closes_every_session_on_validation_or_group_failure(monkeypatch, failure):
    from types import SimpleNamespace
    from n6705c.core.instrument import Identity
    from n6705c_seq import execute

    closed = []
    def transport(resource, **kwargs):
        return SimpleNamespace(_inst=SimpleNamespace(), resource=resource,
                               close=lambda: closed.append(resource))
    def wrap(t):
        t.identity = Identity("Keysight", "N6705C", "SN" if failure == "identity" else t.resource)
        return t
    def group(items):
        raise RuntimeError("group failed")
    monkeypatch.setattr(execute, "VisaTransport", transport)
    monkeypatch.setattr(execute.N6705C, "from_transport", wrap)
    monkeypatch.setattr(execute, "InstrumentGroup", group)
    with pytest.raises(execute.PlanRejected if failure == "identity" else RuntimeError,
                       match="duplicate instrument" if failure == "identity" else "group failed"):
        execute.connect_group(["a", "b"])
    assert closed == ["a", "b"]


def test_identity_comparison_uses_manufacturer_and_nonempty_serial():
    from n6705c.core.instrument import Identity
    from n6705c_seq.execute import PlanRejected, check_unique_identities

    check_unique_identities([Identity("A", serial=""), Identity("A", serial=""),
                             Identity("B", serial="SN"), Identity("C", serial="SN")])
    with pytest.raises(PlanRejected, match="SN"):
        check_unique_identities([Identity("A", serial="sn"), Identity("a", serial="SN")])


def test_each_frame_is_started_by_one_init_for_all_its_channels():
    group = demo(2)
    run_plan(group, [row(c) for c in range(1, 9)])
    for inst in group.instruments:
        cmds = sent(inst)
        assert [c for c in cmds if c.startswith("INIT:TRAN")] == ["INIT:TRAN (@1,2,3,4)"]
        assert "*TRG" not in cmds  # the unit starts at INIT; a trigger would only mislead
        assert any("ARB" in c for c in cmds)


def test_global_channels_are_renumbered_per_frame():
    group = demo(2)
    run_plan(group, [row(c) for c in range(1, 6)])  # CH5 = frame 2, local channel 1
    f2 = sent(group.instruments[1])
    assert any("(@1)" in c and "ARB" in c for c in f2)
    assert not any("(@2)" in c and "ARB" in c for c in f2)


def test_current_limit_is_sent_only_when_given():
    group = demo(1)
    run_plan(group, [row(1, limit=0.5), row(2)])
    cmds = sent(group.instruments[0])
    assert any(c.startswith("CURR 0.5,(@1)") for c in cmds)
    assert not any(c.startswith("CURR ") and "(@2)" in c for c in cmds)  # set, not CURR:RANG? probe


def test_too_few_frames_is_refused_before_anything_is_switched_on():
    group = demo(1)
    with pytest.raises(ValueError, match="frame"):
        run_plan(group, [row(c) for c in range(1, 6)])
    assert not any(c.startswith("OUTP ON") for c in sent(group.instruments[0]))


def test_voltage_above_module_limit_is_refused_before_output_on():
    group = demo(1)
    with pytest.raises(ValueError):
        run_plan(group, [row(1, high=500.0)])
    assert not any(c.startswith("OUTP ON") for c in sent(group.instruments[0]))


def test_outputs_are_off_after_the_run():
    group = demo(2)
    run_plan(group, [row(1), row(5)])
    for inst in group.instruments:
        assert not any(inst.output_state(inst.populated_channels).values())


def test_outputs_are_forced_off_if_the_start_fails(monkeypatch):
    group = demo(2)
    import n6705c_seq.execute as ex

    def boom(*_, **kwargs):
        raise RuntimeError("link dropped")

    monkeypatch.setattr(ex, "start_together", boom)
    with pytest.raises(RuntimeError, match="link dropped"):
        run_plan(group, [row(1), row(5)])
    for inst in group.instruments:
        assert not any(inst.output_state(inst.populated_channels).values())


def test_a_shutdown_that_cannot_be_confirmed_is_an_error(monkeypatch):
    from n6705c.core.instrument import N6705C
    from n6705c_seq.execute import OutputsNotConfirmedOff

    monkeypatch.setattr(N6705C, "all_outputs_off", lambda self: None)  # the stop silently does nothing
    with pytest.raises(OutputsNotConfirmedOff, match="still reports an output on"):
        run_plan(demo(1), [row(1)])


def test_a_short_readback_is_not_a_confirmed_shutdown(monkeypatch):
    from n6705c.core.instrument import N6705C
    from n6705c_seq.execute import OutputsNotConfirmedOff

    monkeypatch.setattr(N6705C, "output_state", lambda self, channels: {})
    with pytest.raises(OutputsNotConfirmedOff, match="answered for"):
        run_plan(demo(1), [row(1)])


def test_a_failed_status_query_fails_the_run_and_turns_outputs_off(monkeypatch):
    from n6705c.core.arb import ArbRunner

    def dead(self):
        raise TimeoutError("no answer")

    monkeypatch.setattr(ArbRunner, "status", dead)
    group = demo(1)
    with pytest.raises(TimeoutError, match="no answer"):
        run_plan(group, [row(1)])
    monkeypatch.undo()
    inst = group.instruments[0]
    assert not any(inst.output_state(inst.populated_channels).values())


def test_a_rejected_plan_is_reported_as_such():
    from n6705c_seq.execute import PlanRejected

    with pytest.raises(PlanRejected):
        run_plan(demo(1), [row(1, high=500.0)])  # beyond the module's range


def test_hold_dc_stops_at_the_high_level_and_leaves_outputs_on():
    group = demo(1)
    run_plan(group, [row(1, high=1.5), row(2, high=2.5)], hold_dc=True)
    inst = group.instruments[0]
    assert all(inst.output_state([1, 2]).values())
    assert not any("TRAP" in c for c in sent(inst))
    assert any(c.startswith("ARB:VOLT:RAMP:END 1.5") for c in sent(inst))


@pytest.mark.parametrize("keep_on", [False, True])
def test_run_functions_plays_constant_dwell_and_controls_outputs(keep_on):
    from n6705c.core.arb import ArbSpec, ArbState, ConstantDwellArb, GroupArbRunner
    from n6705c.core.function import ChannelFunction
    from n6705c_seq.execute import run_functions

    group = demo(1)
    functions = [
        ChannelFunction(
            channel=channel,
            voltage=levels[0],
            output_on=True,
            arb_enabled=True,
            spec=ArbSpec(
                channel=channel,
                waveform=ConstantDwellArb(levels=levels, dwell=10.24e-6 * 100),
                count=3,
                terminate_last=True,
            ),
        )
        for channel, levels in [(1, [0.0, 0.5, 1.0]), (2, [0.0, 1.0, 2.0])]
    ]
    runner = run_functions(group, functions, keep_on=keep_on)
    assert isinstance(runner, GroupArbRunner)
    assert not runner.is_running
    assert all(arb.state is ArbState.DONE for frame in runner.runners for arb in frame.runners)
    inst = group.instruments[0]
    cmds = sent(inst)
    for channel in [1, 2]:
        assert any(c.startswith("ARB:VOLT:CDW ") and f"(@{channel})" in c for c in cmds)
        assert f"ARB:COUN 3,(@{channel})" in cmds
    assert inst.output_state(inst.populated_channels) == {1: keep_on, 2: keep_on, 3: False, 4: False}


def test_run_functions_rejects_empty_input_before_instrument_commands():
    from n6705c_seq.execute import PlanRejected, run_functions

    group = demo(1)
    inst = group.instruments[0]
    before = sent(inst)
    with pytest.raises(PlanRejected, match="no enabled channels in the table"):
        run_functions(group, [])
    assert sent(inst) == before


@pytest.mark.parametrize("which", [[1], [0, 1]])  # a mix, then all E36441A
def test_e36441a_group_is_rejected_before_setting_commands(which):
    from n6705c_seq.execute import PlanRejected

    group = demo(2)
    for i in which:
        object.__setattr__(group.instruments[i].identity, "model", "E36441A")  # frozen
    before = [sent(inst) for inst in group.instruments]
    with pytest.raises(PlanRejected, match="E36441A"):
        run_plan(group, [row(1), row(5)])
    assert [sent(inst) for inst in group.instruments] == before


def test_outputs_off_queries_all_channels_together():
    from n6705c_seq.execute import outputs_off

    group = demo(1)
    inst = group.instruments[0]
    before = len(sent(inst))
    outputs_off(group)
    assert [cmd for cmd in sent(inst)[before:] if cmd.startswith("OUTP?")] == [
        "OUTP? (@1,2,3,4)"
    ]


@pytest.mark.parametrize("entry", ["plan", "functions"])
@pytest.mark.parametrize("mode", ["normal", "failure", "keep_on"])
def test_cleanup_callback_only_precedes_outputs_off(monkeypatch, entry, mode):
    from n6705c_seq import execute
    from n6705c_seq.plan import to_functions

    group = demo(1)
    events = []
    def main(*args):
        assert events == []
        if mode == "failure":
            raise RuntimeError("main failed")
    monkeypatch.setattr(execute, "_wait", main)
    original_apply = execute._apply_levels
    def apply(*args):
        assert events == []
        original_apply(*args)
    monkeypatch.setattr(execute, "_apply_levels", apply)
    off = execute.outputs_off
    def cleanup(group):
        assert events == ["callback"]
        events.append("off")
        off(group)
    monkeypatch.setattr(execute, "outputs_off", cleanup)
    kwargs = {"on_cleanup": lambda: events.append("callback")}
    if entry == "plan":
        run = lambda: execute.run_plan(group, [row(1)], hold_dc=mode == "keep_on", **kwargs)
    else:
        run = lambda: execute.run_functions(group, to_functions([row(1)]),
                                           keep_on=mode == "keep_on", **kwargs)
    if mode == "failure":
        with pytest.raises(RuntimeError, match="main failed"):
            run()
    else:
        run()
    assert events == ([] if mode == "keep_on" else ["callback", "off"])


def test_connect_group_closes_transport_when_wrapping_fails(monkeypatch):
    from n6705c_seq import execute

    closed = []
    class FakeTransport:
        def __init__(self, resource, **kwargs):
            self.resource, self._inst = resource, type("Inst", (), {})()
        def close(self):
            closed.append(self.resource)
            if self.resource == "a":
                raise OSError("a stuck")
    class FakeInstrument:
        @staticmethod
        def from_transport(transport):
            if transport.resource == "c":
                transport.close()
                raise RuntimeError("idn failed")
            return transport
    monkeypatch.setattr(execute, "VisaTransport", FakeTransport)
    monkeypatch.setattr(execute, "N6705C", FakeInstrument)
    with pytest.raises(RuntimeError, match="idn failed") as info:
        execute.connect_group(["a", "b", "c"])
    assert closed == ["c", "a", "b"]
    assert "frame 1 (a stuck)" in info.value.__notes__[0]


def test_run_plan_switches_off_even_if_cleanup_callback_fails(monkeypatch):
    from n6705c_seq import execute

    offs = []
    monkeypatch.setattr(execute, "outputs_off", lambda group: offs.append(group))
    monkeypatch.setattr(execute, "_wait", lambda *a: (_ for _ in ()).throw(RuntimeError("wait failed")))
    def bad_callback():
        raise OSError("callback broke")
    group = demo(1)
    with pytest.raises(RuntimeError, match="wait failed") as info:
        run_plan(group, [row(1)], on_cleanup=bad_callback)
    assert offs == [group] and "callback broke" in info.value.__notes__[0]


def test_all_sources_are_checked_before_enabling_outputs(monkeypatch):
    from n6705c_seq import execute

    group = demo(2)
    apply_levels = execute._apply_levels

    def apply(*args):
        for inst in group.instruments:
            commands = sent(inst)
            assert "TRIG:TRAN:SOUR IMM,(@1)" in commands
            assert "TRIG:ARB:SOUR IMM,(@1)" in commands
            assert not any(c.startswith(("VOLT ", "CURR ", "OUTP ON", "ARB:")) for c in commands)
        apply_levels(*args)

    enabled = []
    def wrap(set_output):
        def enable(channels, on):
            if on:
                enabled.append(channels)
                for inst in group.instruments:
                    assert "TRIG:ARB:SOUR IMM,(@1)" in sent(inst)
                    assert not any(c.startswith("INIT:TRAN") for c in sent(inst))
            set_output(channels, on)
        return enable

    for inst in group.instruments:
        monkeypatch.setattr(inst, "set_output", wrap(inst.set_output))
    monkeypatch.setattr(execute, "_apply_levels", apply)
    run_plan(group, [row(1), row(5)])
    assert len(enabled) == 2
    for inst in group.instruments:
        cmds = sent(inst)
        assert cmds.index("TRIG:ARB:SOUR IMM,(@1)") < cmds.index("OUTP ON,(@1)")
        assert cmds.index("OUTP ON,(@1)") < cmds.index("INIT:TRAN (@1)")


@pytest.mark.parametrize("capture_enabled", [False, True])
@pytest.mark.parametrize("entry", ["plan", "functions"])
def test_trigger_sources_levels_output_load_and_init_keep_hardware_order(monkeypatch, entry, capture_enabled):
    from n6705c.core.arb import GroupArbRunner
    from n6705c_seq import execute
    from n6705c_seq.plan import to_functions

    group = demo(2)
    load = GroupArbRunner.load
    loaded = []

    def load_after_output_on(runner, before_each=None):
        for inst in group.instruments:
            commands = sent(inst)
            assert "OUTP ON,(@1)" in commands
            assert not any(c.startswith(("ARB:", "INIT:TRAN")) for c in commands)
        loaded.append(runner)
        load(runner, before_each)

    monkeypatch.setattr(GroupArbRunner, "load", load_after_output_on)
    rows = [row(1, limit=0.5), row(5, limit=0.5)]
    capture = {} if capture_enabled else None
    if entry == "plan":
        execute.run_plan(group, rows, capture=capture)
    else:
        execute.run_functions(group, to_functions(rows), capture=capture)
    assert len(loaded) == 1
    for inst in group.instruments:
        commands = sent(inst)
        tran = "TRIG:TRAN:SOUR IMM,(@1)"
        arb = "TRIG:ARB:SOUR IMM,(@1)"
        voltage, current = commands.index("VOLT 0,(@1)"), commands.index("CURR 0.5,(@1)")
        output = commands.index("OUTP ON,(@1)")
        arb_settings = [i for i, c in enumerate(commands) if c.startswith("ARB:")]
        init = commands.index("INIT:TRAN (@1)")
        assert commands.index(tran) < commands.index(arb) < current < voltage < output
        assert output < min(arb_settings) <= max(arb_settings) < init
        assert commands.count(tran) == commands.count(arb) == 2
        assert max(arb_settings) < max(i for i, c in enumerate(commands) if c == tran)
        assert max(i for i, c in enumerate(commands) if c == tran) < max(
            i for i, c in enumerate(commands) if c == arb) < init
        if capture_enabled:
            assert max(arb_settings) < commands.index("INIT:IMM:ACQ (@1)") < init


@pytest.mark.parametrize("rejected_frame", [0, 1])
def test_rejected_arb_source_aborts_before_output_on_and_forces_all_off(monkeypatch, rejected_frame):
    group = demo(2)
    # Include a pre-existing output: the failure must still force it off.
    group.instruments[0].set_output([2], True)
    before = [len(sent(inst)) for inst in group.instruments]
    fake = group.instruments[rejected_frame].session._transport
    write = fake.write

    def reject(command):
        if command.startswith("TRIG:ARB:SOUR"):
            fake.errors.append((-113, "Undefined header"))
        else:
            write(command)

    monkeypatch.setattr(fake, "write", reject)
    with pytest.raises(Exception, match="-113"):
        run_plan(group, [row(1), row(5)])
    for index, inst in enumerate(group.instruments):
        commands = sent(inst)[before[index]:]
        assert not any(c.startswith(("VOLT ", "CURR ", "OUTP ON", "ARB:", "INIT:TRAN")) for c in commands)
        assert any(c.startswith("OUTP OFF") for c in commands)
        assert not any(inst.output_state(inst.populated_channels).values())


@pytest.mark.parametrize("override,rate,expected", [
    (0, 2, True), (1, 2, False), (0, 500, False), (1, 500, False),
])
def test_slew_warning_uses_override_and_plan_required_rate(override, rate, expected):
    from n6705c_seq.execute import slew_warnings
    from n6705c_seq.i18n import tr
    from n6705c_seq.plan import to_functions

    group = demo(2)
    channel = group.instruments[1].session._transport.channels[2]
    channel.voltage_slew_override = bool(override)
    channel.voltage_slew_rate = rate
    warnings = slew_warnings(group, to_functions([row(1), row(6)]))
    assert warnings == ([tr("slew_warning", channel="F2:CH2", actual=float(rate),
                            required=500.0)] if expected else [])
    for instrument in group.instruments:
        assert not any(c.startswith("VOLT:SLEW? MAX") for c in sent(instrument))


def test_slew_default_rst_state_does_not_warn():
    _assert_slew_rate_against_plan(3300, False, False)


def test_slew_user_rate_below_plan_requirement_warns():
    _assert_slew_rate_against_plan(2, False, True)


@pytest.mark.parametrize("rate", [9.9e37, 1e37])
def test_slew_inf_sentinel_rate_never_warns(rate):
    _assert_slew_rate_against_plan(rate, False, False)


def test_slew_rate_between_need_and_max_does_not_warn():
    _assert_slew_rate_against_plan(1000, False, False)


def test_slew_override_set_never_warns():
    _assert_slew_rate_against_plan(2, True, False)


def _assert_slew_rate_against_plan(rate, override, expected):
    from n6705c_seq.execute import slew_warnings
    from n6705c_seq.i18n import tr
    from n6705c_seq.plan import to_functions

    group = demo(1)
    channel = group.instruments[0].session._transport.channels[1]
    channel.voltage_slew_override = override
    channel.voltage_slew_rate = rate
    channel.voltage_slew_maximum = 9.9e37
    assert slew_warnings(group, to_functions([row(1)])) == (
        [tr("slew_warning", channel="F1:CH1", actual=2.0, required=500.0)] if expected else [])
    assert not any(c.startswith("VOLT:SLEW? MAX") for c in sent(group.instruments[0]))


@pytest.mark.parametrize("shape", ["step", "pulse", "zero_edges"])
def test_slew_zero_duration_jumps_do_not_require_rate(shape):
    from n6705c.core.arb import ArbSpec, PulseArb, StepArb, TrapezoidArb
    from n6705c.core.function import ChannelFunction
    from n6705c_seq.execute import slew_warnings

    waveform = {"step": StepArb(), "pulse": PulseArb(),
                "zero_edges": TrapezoidArb(rise_time=0, fall_time=0)}[shape]
    group = demo(1)
    group.instruments[0].session._transport.channels[1].voltage_slew_rate = 0
    fn = ChannelFunction(1, arb_enabled=True, spec=ArbSpec(1, waveform))
    assert slew_warnings(group, [fn]) == []


@pytest.mark.parametrize("sequence", [False, True])
def test_slew_uses_maximum_requirement_across_channel_functions(sequence):
    from n6705c.core.arb import ArbSequence, ArbSpec, RampArb, SequenceStep
    from n6705c.core.function import ChannelFunction
    from n6705c_seq.execute import slew_warnings
    from n6705c_seq.i18n import tr

    # Falling ramps count too; slower functions on the same channel cannot mask them.
    fast = RampArb(start_level=2, end_level=0, rise_time=0.002, start_time=0, end_time=0)
    slow = RampArb(start_level=0, end_level=1, rise_time=0.01, start_time=0, end_time=0)
    specs = ([ArbSequence(1, [SequenceStep(fast), SequenceStep(slow)])] if sequence
             else [ArbSpec(1, fast), ArbSpec(1, slow)])
    functions = [ChannelFunction(1, arb_enabled=True, spec=spec) for spec in specs]
    group = demo(1)
    group.instruments[0].session._transport.channels[1].voltage_slew_rate = 600
    assert slew_warnings(group, functions) == [
        tr("slew_warning", channel="F1:CH1", actual=600.0, required=1000.0)]


def test_warning_callback_precedes_output_on_and_run_continues():
    from n6705c_seq.execute import run_functions
    from n6705c_seq.plan import to_functions

    group = demo(1)
    inst = group.instruments[0]
    inst.session.write_checked("VOLT:SLEW 2,(@1)")
    warnings = []

    def warning(text):
        assert not any(c.startswith("OUTP ON") for c in sent(inst))
        warnings.append(text)

    run_functions(group, to_functions([row(1)]), on_warning=warning)
    assert len(warnings) == 1
    assert any(c.startswith("INIT:TRAN") for c in sent(inst))
    assert not any(inst.output_state(inst.populated_channels).values())


def test_missing_warning_callback_logs_warning(caplog):
    group = demo(1)
    group.instruments[0].session.write_checked("VOLT:SLEW 2,(@1)")
    run_plan(group, [row(1)])
    assert "F1:CH1" in caplog.text
    record = next(record for record in caplog.records if "F1:CH1" in record.getMessage())
    assert record.msg == "%s" and len(record.args) == 1


@pytest.mark.parametrize("query", ["VOLT:SLEW:MAX? (@1)", "VOLT:SLEW? (@1)"])
@pytest.mark.parametrize("code", [-113, 323])
def test_rejected_slew_probe_logs_raw_reply_and_error_but_run_continues(monkeypatch, caplog, query, code):
    group = demo(1)
    inst = group.instruments[0]
    inst.session.write_checked("VOLT:SLEW 2,(@1)")
    fake = inst.session._transport
    original = fake.query

    def reject(command):
        if command == query:
            fake.errors.append((code, "Probe rejected"))
            return "2"  # Even a numeric response must not hide the SCPI error.
        return original(command)

    monkeypatch.setattr(fake, "query", reject)
    warnings = []
    run_plan(group, [row(1)], on_warning=warnings.append)
    assert warnings == []
    assert query in caplog.text and "'2'" in caplog.text and str(code) in caplog.text
    assert "Probe rejected" in caplog.text
    assert not fake.errors
    assert "INIT:TRAN (@1)" in sent(inst)


@pytest.mark.parametrize("check_fails", [False, True])
def test_slew_timeout_logs_query_and_error_check_failures_but_run_continues(monkeypatch, caplog, check_fails):
    group = demo(1)
    inst = group.instruments[0]
    fake = inst.session._transport
    query = fake.query
    command = "VOLT:SLEW? (@1)"

    def timeout(probe):
        if probe == command:
            if check_fails:
                fake.errors.append((-113, "Slew error check rejected"))
            raise TimeoutError("Slew query timed out")
        return query(probe)

    monkeypatch.setattr(fake, "query", timeout)
    warnings = []
    run_plan(group, [row(1)], on_warning=warnings.append)
    assert warnings == []
    records = [r for r in caplog.records if command in r.getMessage()]
    assert len(records) == (2 if check_fails else 1)
    assert any("Slew query timed out" in r.getMessage() for r in records)
    if check_fails:
        assert any("-113" in r.getMessage() and "Slew error check rejected" in r.getMessage()
                   for r in records)
    assert not fake.errors
    assert "INIT:TRAN (@1)" in sent(inst)
    assert not any(inst.output_state(inst.populated_channels).values())


@pytest.mark.parametrize("reply", ["", "nan", "1,2"])
def test_malformed_slew_reply_is_nonfatal(monkeypatch, caplog, reply):
    group = demo(1)
    session = group.instruments[0].session
    original = session.query
    monkeypatch.setattr(session, "query", lambda command: reply if command == "VOLT:SLEW? (@1)"
                        else original(command))
    warnings = []
    run_plan(group, [row(1)], on_warning=warnings.append)
    assert warnings == [] and "slew query VOLT:SLEW? (@1)" in caplog.text
    assert repr(reply) in caplog.text


def test_fake_slew_defaults_coupling_prefixes_and_channel_order():
    from n6705c.core.fake import FakeN6705C

    fake = FakeN6705C()
    assert fake.query("VOLT:SLEW? (@2,1)") == fake.query("VOLT:SLEW? MAX,(@2,1)")
    assert fake.query("SOUR:VOLT:SLEW:MAX? (@2,1)") == "0,0"
    fake.write("SOURCE:VOLTAGE:SLEW 2,(@1)")
    fake.write("VOLT:SLEW 3,(@2)")
    assert fake.query("SOURCE:VOLTAGE:SLEW? (@2,1)") == "3.0,2.0"
    assert fake.query("VOLT:SLEW:MAX? (@2,1)") == "0,0"
    for value in ("MAX", "INF"):
        fake.write(f"VOLT:SLEW {value},(@1)")
        assert fake.query("VOLT:SLEW? (@1)") == fake.query("SOUR:VOLT:SLEW? MAX,(@1)")
        assert fake.query("VOLT:SLEW:MAX? (@2,1)") == "0,1"
    fake.write("VOLT:SLEW 4,(@1)")
    assert fake.query("VOLT:SLEW:MAX? (@1)") == "0"
    assert fake.query("SYST:ERR?").startswith("+0,")
    fake.write("UNKNOWN:HEADER")
    assert fake.query("SYST:ERR?").startswith("-113,")


def test_fake_arb_source_storage_does_not_change_init_behavior():
    from n6705c.core.fake import FakeN6705C

    fake = FakeN6705C()
    assert fake.query("TRIG:ARB:SOUR? (@2,1)") == "IMM,IMM"
    fake.write("TRIG:ARB:SOUR BUS,(@1)")
    assert fake.query("TRIGGER:ARB:SOURCE? (@2,1)") == "IMM,BUS"
    fake.write("ARB:FUNC:SHAP RAMP,(@1,2)")
    fake.write("TRIG:TRAN:SOUR IMM,(@1)")
    fake.write("TRIG:TRAN:SOUR BUS,(@2)")
    fake.write("INIT:TRAN (@1,2)")
    assert fake.channels[1].tran_running
    assert not fake.channels[2].tran_running
    assert fake.query("SYST:ERR?").startswith("+0,")


class _Session:
    def __init__(self, reject_list):
        self.reject_list, self.sent = reject_list, []

    def write_checked(self, command):
        from n6705c.core.session import ScpiError
        self.sent.append(command)
        if self.reject_list and "(@" in command:
            raise ScpiError(-108, "Parameter not allowed", command)


@pytest.mark.parametrize("reject, expected", [
    (False, ["TRIG:ARB:SOUR IMM,(@1,2)"]),
    (True, ["TRIG:ARB:SOUR IMM,(@1,2)", "TRIG:ARB:SOUR IMM"]),  # E.02.09 is frame-wide
])
def test_arb_source_falls_back_to_frame_wide_form_on_minus_108(reject, expected):
    from types import SimpleNamespace
    from n6705c_seq.execute import _set_arb_source_imm
    inst = SimpleNamespace(session=_Session(reject))
    _set_arb_source_imm(inst, [1, 2])
    assert inst.session.sent == expected


def test_arb_source_other_errors_still_raise():
    from types import SimpleNamespace
    from n6705c.core.session import ScpiError
    from n6705c_seq.execute import _set_arb_source_imm

    class Bad:
        def write_checked(self, command):
            raise ScpiError(-221, "Settings conflict", command)
    with pytest.raises(ScpiError):
        _set_arb_source_imm(SimpleNamespace(session=Bad()), [1])


def _cmds(inst, start):
    return [c for c in sent(inst)[start:] if c.startswith(("VOLT ", "CURR", "OUTP ON", "OUTP OFF", "ABOR", "INIT:TRAN"))]


@pytest.mark.parametrize("setup", ["cont", "running"])
def test_active_transient_or_continuous_rejected_without_writes(monkeypatch, setup):
    from n6705c.core.status import OperationStatus
    from n6705c_seq import execute

    group = demo(1)
    inst = group.instruments[0]
    if setup == "cont":
        inst.session.write("INIT:CONT:TRAN ON,(@1)")
    else:
        monkeypatch.setattr(inst, "operation_status", lambda ch: {c: OperationStatus.TRAN_ACTIVE for c in ch})
    before = len(sent(inst))
    with pytest.raises(execute.PlanRejected, match="CH1"):
        run_plan(group, [row(1)])
    assert _cmds(inst, before) == []


@pytest.mark.parametrize("reply", ["", "x", "0,0", TimeoutError("t")])
def test_unreadable_transient_state_rejected(monkeypatch, reply):
    from n6705c_seq import execute

    group = demo(1)
    inst = group.instruments[0]
    query = inst.session.query
    def answer(command):
        if command.startswith("INIT:CONT:TRAN?"):
            if isinstance(reply, Exception):
                raise reply
            return reply
        return query(command)
    monkeypatch.setattr(inst.session, "query", answer)
    with pytest.raises(execute.PlanRejected, match="frame 1"):
        run_plan(group, [row(1)])


def test_leftover_rise_delay_rejected_without_writes():
    from n6705c_seq import execute

    group = demo(1)
    inst = group.instruments[0]
    inst.session.write("OUTP:DEL:RISE 0.5,(@1)")
    before = len(sent(inst))
    with pytest.raises(execute.PlanRejected, match="rise delay"):
        run_plan(group, [row(1)])
    assert _cmds(inst, before) == []


@pytest.mark.parametrize("reply", ["nan", "-1"])
def test_non_positive_or_nan_rise_delay_rejected(monkeypatch, reply):
    from n6705c_seq import execute

    group = demo(1)
    inst = group.instruments[0]
    query = inst.session.query
    monkeypatch.setattr(inst.session, "query",
                        lambda c: reply if c.startswith("OUTP:DEL:RISE?") else query(c))
    with pytest.raises(execute.PlanRejected, match="rise delay"):
        run_plan(group, [row(1)])


def test_unreadable_rise_delay_rejected(monkeypatch):
    from n6705c_seq import execute

    group = demo(1)
    inst = group.instruments[0]
    query = inst.session.query
    def answer(command):
        if command.startswith("OUTP:DEL:RISE?"):
            raise TimeoutError("t")
        return query(command)
    monkeypatch.setattr(inst.session, "query", answer)
    with pytest.raises(execute.PlanRejected, match="rise delay"):
        run_plan(group, [row(1)])


def test_running_reports_sequence_free_runner_channels():
    from types import SimpleNamespace as NS
    from n6705c_seq.execute import _running

    inst = object()
    arb = NS(is_running=True)  # no .spec: only channels from the frame are trusted
    frame = NS(instrument=inst, runners=[arb, NS(is_running=False)], channels=[3, 4])
    runner = NS(group=NS(instruments=[inst]), runners=[frame])
    assert len(_running(runner)) == 1


def test_stop_switches_off_even_with_hold_dc(monkeypatch):
    import threading
    from n6705c_seq import execute
    from n6705c_seq.execute import run_plan

    group = demo(1)
    stop = threading.Event()
    monkeypatch.setattr(execute, "_wait", lambda runner, ev: ev.set())  # stop pressed while running
    run_plan(group, [row(1)], hold_dc=True, stop=stop)
    assert any(c.startswith("OUTP OFF") for c in sent(group.instruments[0]))
    monkeypatch.undo()
    group2 = demo(1)
    run_plan(group2, [row(1)], hold_dc=True)
    assert not any(c.startswith("OUTP OFF") for c in sent(group2.instruments[0]))


def test_runner_stopped_flag_reports_how_the_run_ended(monkeypatch):
    import threading
    from n6705c_seq import execute
    from n6705c_seq.execute import run_plan

    assert run_plan(demo(1), [row(1)], hold_dc=True).stopped is False
    stop = threading.Event()
    monkeypatch.setattr(execute, "_wait", lambda runner, ev: ev.set())
    assert run_plan(demo(1), [row(1)], hold_dc=True, stop=stop).stopped is True
    # a stop that arrives after the run has finished must not rewrite the result
    late = threading.Event()
    monkeypatch.setattr(execute, "_wait", lambda runner, ev: None)
    runner = run_plan(demo(1), [row(1)], hold_dc=True, stop=late)
    late.set()
    assert runner.stopped is False


def test_stop_before_start_sends_no_output_on():
    import threading
    from n6705c_seq.execute import PlanRejected, run_plan

    group = demo(1)
    stop = threading.Event()
    stop.set()
    with pytest.raises(PlanRejected):
        run_plan(group, [row(1)], hold_dc=True, stop=stop)
    cmds = sent(group.instruments[0])
    assert not any(c.startswith(("OUTP ON", "INIT:TRAN", "INIT:ACQ", "INIT (@")) for c in cmds)
    assert any(c.startswith("OUTP OFF") for c in cmds)


def _stop_after(session, stop, when):
    """Set ``stop`` right after the first write that ``when(command)`` accepts."""
    for name in ("write", "write_checked"):
        original = getattr(session, name)

        def wrapped(command, *args, _original=original, **kwargs):
            result = _original(command, *args, **kwargs)
            if when(command):
                stop.set()
            return result
        setattr(session, name, wrapped)


_STARTS = ("OUTP ON", "INIT:TRAN", "*TRG")


def _after(cmds, prefix):
    return cmds[next(i for i, c in enumerate(cmds) if c.startswith(prefix)) + 1:]


def test_stop_mid_setup_sends_no_volt_output_on_or_init():
    import threading
    from n6705c_seq.execute import PlanRejected, run_plan

    group = demo(1)
    inst = group.instruments[0]
    stop = threading.Event()
    _stop_after(inst.session, stop, lambda c: c.startswith("CURR"))
    with pytest.raises(PlanRejected, match="stopped"):
        run_plan(group, [row(1, limit=0.5)], stop=stop)
    rest = _after(sent(inst), "CURR")
    assert not any(c.startswith(("VOLT ", "ARB:") + _STARTS) for c in rest)
    assert any(c.startswith("OUTP OFF") for c in rest)
    assert not any(inst.output_state(inst.populated_channels).values())


def test_stop_while_outputs_come_on_skips_the_arb_download():
    import threading
    from n6705c_seq.execute import PlanRejected, run_plan

    group = demo(1)
    inst = group.instruments[0]
    stop = threading.Event()
    _stop_after(inst.session, stop, lambda c: c.startswith("OUTP ON"))
    with pytest.raises(PlanRejected, match="stopped"):
        run_plan(group, [row(1), row(2)], stop=stop)
    rest = _after(sent(inst), "OUTP ON")
    assert not any(c.startswith(("ARB:", "VOLT:MODE") + _STARTS) for c in rest)
    assert not any(inst.output_state(inst.populated_channels).values())


@pytest.mark.parametrize("capture", [None, {}])
def test_stop_while_start_sets_trigger_sources_sends_no_init(capture):
    import threading
    from n6705c_seq.execute import PlanRejected, run_plan

    group = demo(1)
    inst = group.instruments[0]
    stop = threading.Event()
    # run_functions sets the sources once before OUTP ON; start_together sets them again
    _stop_after(inst.session, stop,
                lambda c: c.startswith("TRIG:ARB:SOUR") and "OUTP ON,(@1)" in sent(inst))
    with pytest.raises(PlanRejected, match="stopped"):
        run_plan(group, [row(1)], capture=capture, stop=stop)
    cmds = sent(inst)
    assert "OUTP ON,(@1)" in cmds  # the stop really landed inside start_together
    assert not any(c.startswith(("INIT:TRAN", "*TRG")) for c in cmds)
    assert not any(inst.output_state(inst.populated_channels).values())


def test_stop_after_init_sends_no_trg():
    import threading
    from n6705c_seq.execute import PlanRejected, run_plan

    group = demo(1)
    inst = group.instruments[0]
    stop = threading.Event()
    _stop_after(inst.session, stop, lambda c: c.startswith("INIT:TRAN"))
    with pytest.raises(PlanRejected, match="stopped"):
        run_plan(group, [row(1)], capture={}, stop=stop)
    assert "*TRG" not in sent(inst)
    assert not any(inst.output_state(inst.populated_channels).values())


def test_write_csv_failure_keeps_old_file(tmp_path):
    from n6705c_seq.plan import write_csv

    path = tmp_path / "p.csv"
    path.write_text("old")
    with pytest.raises(Exception):
        write_csv([object()], path)
    assert path.read_text() == "old" and not (tmp_path / "p.csv.tmp").exists()


@pytest.mark.parametrize("sense,want", [("2wire", "INT"), ("4wire", "EXT"), ("", None)])
def test_sense_mode_written_before_output_on(sense, want):
    from n6705c.core.function import ChannelFunction

    group = demo(1)
    fn = ChannelFunction(channel=1, voltage=1.0, current=0.5, output_on=True, sense=sense)
    from n6705c_seq import execute
    execute._apply_levels(group, [fn])
    cmds = sent(group.instruments[0])
    sens = [c for c in cmds if c.startswith("VOLT:SENS:SOUR")]
    assert sens == ([f"VOLT:SENS:SOUR {want},(@1)"] if want else [])
    if want:
        assert cmds.index(sens[0]) < cmds.index("OUTP ON,(@1)")


def test_high_bandwidth_rejects_2wire_but_allows_4wire():
    from dataclasses import replace
    from n6705c_seq import execute
    from n6705c_seq.plan import to_functions

    group = InstrumentGroup.demo(frames=1, slots=("N6791A", "N6781A"))
    inst = group.instruments[0]
    inst.session.write("VOLT:SENS:SOUR EXT,(@2)")
    inst.session.write("VOLT:BWID HIGH1,(@2)")
    before = len(sent(inst))
    with pytest.raises(execute.PlanRejected, match="4-wire"):
        run_plan(group, [replace(row(2), sense="2wire")])
    assert _cmds(inst, before) == []
    run_plan(group, [replace(row(2), sense="4wire")])
    assert any(c == "VOLT:SENS:SOUR EXT,(@2)" for c in sent(inst))


def test_seq_csv_sense_roundtrip_and_validation(tmp_path):
    from dataclasses import replace
    from n6705c_seq.plan import load_csv, write_csv

    path = tmp_path / "t.csv"
    write_csv([replace(row(1), sense="4wire"), row(2)], path)
    assert [r.sense for r in load_csv(path)] == ["4wire", ""]
    path.write_text(path.read_text().replace("4wire", "5wire"))
    with pytest.raises(ValueError, match="sense"):
        load_csv(path)


def test_fire_together_reports_root_cause_not_barrier_error():
    import threading
    from n6705c_seq.execute import fire_together

    def bad():
        raise ValueError("root cause")

    def late():
        raise threading.BrokenBarrierError()

    for actions in ([late, bad], [bad, late]):
        with pytest.raises(ValueError, match="root cause"):
            fire_together(actions)


@pytest.mark.parametrize("header, reply", [
    ("FUNC", "CURR"), ("FUNC", ""), ("FUNC", TimeoutError("unreadable")),
    ("EMUL", "BATT"), ("EMUL", ""), ("EMUL", "unknown"),
    ("EMUL", TimeoutError("unreadable")),
])
def test_smu_mode_rejected_before_writes_on_any_frame(monkeypatch, header, reply):
    from n6705c_seq import execute

    group = InstrumentGroup.demo(frames=2, slots=("N6781A",))
    session = group.instruments[1].session
    original = session.query
    def query(command):
        if command == f"{header}? (@1)":
            if isinstance(reply, Exception):
                raise reply
            return reply
        return original(command)
    monkeypatch.setattr(session, "query", query)
    writes = []
    for inst in group.instruments:
        monkeypatch.setattr(inst.session, "write", writes.append)
    with pytest.raises(execute.PlanRejected, match="CH5.*before running"):
        run_plan(group, [row(1), row(5)])
    assert writes == []


@pytest.mark.parametrize("emulation", ["PS4Q", "PS2Q", "PS1Q"])
def test_smu_power_supply_modes_and_non_smu_query_boundary(monkeypatch, emulation):
    group = InstrumentGroup.demo(frames=1, slots=("N6781A", "N6752A"))
    transport = group.instruments[0].session._transport
    transport.channels[1].emulation = emulation
    run_plan(group, [row(1), row(2)])
    assert "FUNC? (@1)" in transport.command_log
    assert "EMUL? (@1)" in transport.command_log
    assert "FUNC? (@2)" not in transport.command_log
    assert "EMUL? (@2)" not in transport.command_log


@pytest.mark.parametrize("model", ["N6782A", "N6784A", "N6785A", "N6786A"])
def test_smu_emul_skipped_for_unverified_smu_models_while_func_still_checked(model):
    from n6705c_seq import execute

    group = InstrumentGroup.demo(frames=1, slots=(model,))
    transport = group.instruments[0].session._transport
    run_plan(group, [row(1)])
    assert "FUNC? (@1)" in transport.command_log
    assert "EMUL? (@1)" not in transport.command_log

    transport.channels[1].source_priority = "CURR"
    with pytest.raises(execute.PlanRejected, match="CH1.*FUNC"):
        run_plan(group, [row(1)])


@pytest.mark.parametrize("reply", ["1", "ON", "", "garbage", "0,0", TimeoutError("unreadable")])
def test_output_not_confirmed_off_rejected_on_all_frames(monkeypatch, reply):
    from n6705c_seq import execute

    group = demo(2)
    session = group.instruments[1].session
    original = session.query
    def query(command):
        if command == "OUTP? (@1)":
            if isinstance(reply, Exception):
                raise reply
            return reply
        return original(command)
    monkeypatch.setattr(session, "query", query)
    writes = []
    for inst in group.instruments:
        monkeypatch.setattr(inst.session, "write", writes.append)
    with pytest.raises(execute.PlanRejected, match="CH5.*turn all planned outputs off"):
        run_plan(group, [row(1), row(5)])
    assert writes == []


def test_unplanned_output_on_does_not_block_and_hold_dc_rerun_is_rejected(monkeypatch):
    from n6705c_seq import execute

    group = demo(1)
    group.set_output([2], True)
    run_plan(group, [row(1)], hold_dc=True)
    writes = []
    monkeypatch.setattr(group.instruments[0].session, "write", writes.append)
    with pytest.raises(execute.PlanRejected, match="CH1.*turn all planned outputs off"):
        run_plan(group, [row(1)])
    assert writes == []
    assert group.output_state([1, 2]) == {1: True, 2: True}


def test_failed_capture_fetch_switches_off_even_with_hold_dc(monkeypatch):
    group = demo(1)

    def timeout(*args, **kwargs):
        raise TimeoutError("fetch timed out")

    monkeypatch.setattr(group.instruments[0].session, "query_binary", timeout)
    capture = {}
    run_plan(group, [row(1, high=1.5)], hold_dc=True, capture=capture)
    assert "fetch timed out" in capture["error"]
    assert group.output_state([1]) == {1: False}


def _real32_block(count: int, value: float = 1.25) -> bytes:
    import numpy as np

    payload = np.full(count, value, dtype="<f4").tobytes()
    length = str(len(payload)).encode("ascii")
    return b"#" + str(len(length)).encode("ascii") + length + payload + b"\n"


def test_capture_fetch_empty_block_switches_off_with_hold_dc(monkeypatch):
    group = demo(1)
    monkeypatch.setattr(group.instruments[0].session, "query_binary", lambda cmd: b"#10\n")
    capture = {}
    run_plan(group, [row(1, high=1.5)], hold_dc=True, capture=capture)
    assert "error" in capture
    assert 1 not in capture
    assert group.output_state([1]) == {1: False}


@pytest.mark.parametrize("bad_tail", [
    lambda valid: valid.rstrip(b"\n") + b"," + valid,
    lambda valid: valid.rstrip(b"\n") + b"junk\n",
    lambda valid: valid.rstrip(b"\n") + b"#10\n",
])
def test_capture_fetch_rejects_extra_blocks_and_trailing_garbage(monkeypatch, bad_tail):
    from n6705c_seq.execute import CAPTURE_POINTS

    group = demo(1)
    raw = bad_tail(_real32_block(CAPTURE_POINTS))
    monkeypatch.setattr(group.instruments[0].session, "query_binary", lambda cmd: raw)
    capture = {}
    run_plan(group, [row(1, high=1.5)], hold_dc=True, capture=capture)
    assert "expected exactly one capture block" in capture["error"]
    assert 1 not in capture
    assert group.output_state([1]) == {1: False}


@pytest.mark.parametrize("count", [5999, 6001])
def test_capture_fetch_rejects_wrong_sample_count(monkeypatch, count):
    from n6705c_seq.execute import CAPTURE_POINTS

    group = demo(1)
    raw = _real32_block(count)
    monkeypatch.setattr(group.instruments[0].session, "query_binary", lambda cmd: raw)
    capture = {}
    run_plan(group, [row(1, high=1.5)], hold_dc=True, capture=capture)
    assert f"expected {CAPTURE_POINTS} samples, got {count}" in capture["error"]
    assert 1 not in capture
    assert group.output_state([1]) == {1: False}


def test_capture_fetch_scpi_error_after_valid_binary_switches_off(monkeypatch):
    from n6705c_seq.execute import CAPTURE_POINTS

    group = demo(1)
    inst = group.instruments[0]
    fake = inst.session._transport
    valid = _real32_block(CAPTURE_POINTS)

    def fetch_with_error(command):
        fake.errors.append((-230, "Data corrupt or stale"))
        return valid

    monkeypatch.setattr(inst.session, "query_binary", fetch_with_error)
    capture = {}
    run_plan(group, [row(1, high=1.5)], hold_dc=True, capture=capture)
    assert "-230" in capture["error"]
    assert 1 not in capture
    assert not fake.errors
    assert group.output_state([1]) == {1: False}


def test_capture_fetch_keeps_earlier_channel_and_stops_before_later_channels(monkeypatch):
    from n6705c_seq.execute import CAPTURE_POINTS

    group = demo(1)
    inst = group.instruments[0]
    valid = _real32_block(CAPTURE_POINTS, 1.5)
    queried = []

    def fetch(command):
        queried.append(command)
        if command == "FETC:ARR:VOLT? (@1)":
            return valid
        if command == "FETC:ARR:VOLT? (@2)":
            return b"#10\n"
        raise AssertionError(f"unexpected fetch after CH2 failure: {command}")

    monkeypatch.setattr(inst.session, "query_binary", fetch)
    capture = {}
    run_plan(group, [row(1, high=1.5), row(2, high=1.5), row(3, high=1.5)], hold_dc=True, capture=capture)
    assert queried == ["FETC:ARR:VOLT? (@1)", "FETC:ARR:VOLT? (@2)"]
    assert 1 in capture and len(capture[1][1]) == CAPTURE_POINTS
    assert 2 not in capture and 3 not in capture
    assert capture["error"].startswith("CH2:")
    assert not any(group.output_state([1, 2, 3]).values())


def test_stop_between_frames_output_on_leaves_later_frames_off():
    import threading
    from n6705c_seq.execute import PlanRejected, run_plan

    group = demo(2)
    stop = threading.Event()
    _stop_after(group.instruments[0].session, stop, lambda c: c.startswith("OUTP ON"))
    with pytest.raises(PlanRejected, match="stopped"):
        run_plan(group, [row(1), row(5)], stop=stop)
    assert not any(c.startswith("OUTP ON") for c in sent(group.instruments[1]))


@pytest.mark.parametrize("channels", [(1, 2), (1, 5)])  # same frame, then across frames
def test_stop_during_arb_load_skips_the_remaining_channels(channels):
    import threading
    from n6705c_seq.execute import PlanRejected, run_plan

    group = demo(2)
    stop = threading.Event()
    _stop_after(group.instruments[0].session, stop, lambda c: c.startswith("ARB:"))
    with pytest.raises(PlanRejected, match="stopped"):
        run_plan(group, [row(c) for c in channels], stop=stop)
    inst, local = group.instrument_for(channels[1])
    assert not any(c.startswith("ARB:") and f"(@{local})" in c for c in sent(inst))
    for frame in group.instruments:
        assert not any(frame.output_state(frame.populated_channels).values())


def test_stop_while_arming_capture_leaves_later_frames_unarmed():
    import threading
    from n6705c_seq.execute import PlanRejected, run_plan

    group = demo(2)
    stop = threading.Event()
    _stop_after(group.instruments[0].session, stop, lambda c: c.startswith("INIT:IMM:ACQ"))
    with pytest.raises(PlanRejected, match="stopped"):
        run_plan(group, [row(1), row(5)], capture={}, stop=stop)
    assert not any(c.startswith(("SENS:", "INIT:IMM:ACQ")) for c in sent(group.instruments[1]))


def test_stop_during_capture_fetch_keeps_read_channels_without_error(monkeypatch):
    import threading
    from n6705c_seq.execute import CAPTURE_POINTS, run_plan

    group = demo(1)
    inst = group.instruments[0]
    stop = threading.Event()
    queried = []

    def fetch(command):
        queried.append(command)
        stop.set()
        return _real32_block(CAPTURE_POINTS)

    monkeypatch.setattr(inst.session, "query_binary", fetch)
    capture = {}
    runner = run_plan(group, [row(1), row(2)], hold_dc=True, capture=capture, stop=stop)
    assert queried == ["FETC:ARR:VOLT? (@1)"]
    assert list(capture) == [1]  # no "error" key
    assert runner.stopped
    assert not any(inst.output_state(inst.populated_channels).values())


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), -1.0, 1e6])
def test_invalid_current_limit_rejected_before_any_command(bad):
    from dataclasses import replace
    from n6705c_seq.execute import PlanRejected, run_functions
    from n6705c_seq.plan import to_functions

    group = demo(2)
    functions = to_functions([row(1, limit=0.5), row(5)])
    functions[1] = replace(functions[1], current=bad)
    before = [sent(inst) for inst in group.instruments]
    with pytest.raises(PlanRejected, match="CH5: current limit"):
        run_functions(group, functions)
    assert [sent(inst) for inst in group.instruments] == before


@pytest.mark.parametrize("limit", [None, 0.0, "max"])
def test_unset_or_maximum_current_limit_is_accepted(limit):
    from dataclasses import replace
    from n6705c_seq.execute import run_functions
    from n6705c_seq.plan import to_functions

    group = demo(1)
    if limit == "max":
        limit = group.instruments[0].capabilities[1].current_max
    functions = [replace(fn, current=limit) for fn in to_functions([row(1)])]
    assert not run_functions(group, functions).is_running


def test_normal_completion_turns_off_channels_outside_the_table():
    group = demo(2)
    for inst in group.instruments:
        inst.set_output([3], True)
    run_plan(group, [row(1), row(5)])
    for inst in group.instruments:
        assert not any(inst.output_state(inst.populated_channels).values())

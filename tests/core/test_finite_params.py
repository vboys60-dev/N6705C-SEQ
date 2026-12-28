"""Finite instrument settings and safe sense/bandwidth transitions."""

import math
from dataclasses import fields

import pytest

from n6705c.core.acquire import AcquireConfig
from n6705c.core.arb.delay import delay_spec, delay_waveform, hold_step
from n6705c.core.arb.models import (
    SHAPES,
    ArbLimits,
    ArbSpec,
    ConstantDwellArb,
    ExponentialArb,
    StepArb,
    UserDefinedArb,
)
from n6705c.core.arb.sequence import ArbSequence, SequenceStep
from n6705c.core.capability import ChannelCapability
from n6705c.core.channel_delay import resolve_delay
from n6705c.core.channels import (
    ChannelSettings,
    SenseMode,
    SourcePriority,
    VoltageBandwidth,
    bandwidth_for_capacitance,
)
from n6705c.core.delay import (
    OutputDelay,
    quantisation_error,
    resolution_for,
    round_to_grid,
)
from n6705c.core.fake import FakeN6705C
from n6705c.core.function import ChannelFunction
from n6705c.core.instrument import N6705C
from n6705c.core.session import Session


NONFINITE = [pytest.param(math.nan, id="nan"),
             pytest.param(math.inf, id="inf"),
             pytest.param(-math.inf, id="minus-inf")]
HIGH_BANDWIDTHS = [VoltageBandwidth.HIGH1, VoltageBandwidth.HIGH2,
                   VoltageBandwidth.HIGH3]


@pytest.mark.parametrize("high", HIGH_BANDWIDTHS)
def test_high_to_low_on_fake_has_no_settings_conflict(high):
    fake = FakeN6705C(slots=("N6781A",))
    session = Session(fake)
    instrument = N6705C(session)
    try:
        # Check each command: a later command must not hide an unsafe state.
        for settings in (ChannelSettings(1, SenseMode.REMOTE, high),
                         ChannelSettings(1, SenseMode.LOCAL, VoltageBandwidth.LOW)):
            for command in settings.scpi_commands():
                session.write(command)
                assert session.read_errors() == []
        assert fake.channels[1].sense_source == "INT"
        assert fake.channels[1].voltage_bandwidth == "LOW"
    finally:
        instrument.close()


def test_low_to_high1_through_instrument_has_no_settings_conflict():
    instrument = N6705C.from_transport(FakeN6705C(slots=("N6781A",)))
    try:
        instrument.apply_channel_settings(ChannelSettings(1))
        instrument.apply_channel_settings(
            ChannelSettings(1, SenseMode.REMOTE, VoltageBandwidth.HIGH1)
        )
        assert instrument.session.read_errors() == []
        actual = instrument.channel_settings(1)
        assert actual.sense is SenseMode.REMOTE
        assert actual.bandwidth is VoltageBandwidth.HIGH1
    finally:
        instrument.close()


@pytest.mark.parametrize("bandwidth", list(VoltageBandwidth))
@pytest.mark.parametrize("capability", [None, ChannelCapability(1, model="N6781A")])
def test_scpi_commands_orders_sense_and_bandwidth_directionally(bandwidth, capability):
    sense = SenseMode.REMOTE if bandwidth.requires_remote_sense else SenseMode.LOCAL
    commands = ChannelSettings(1, sense, bandwidth, SourcePriority.CURRENT).scpi_commands(capability)
    sense_index = commands.index(f"VOLT:SENS:SOUR {sense.value},(@1)")
    bandwidth_index = commands.index(f"VOLT:BWID {bandwidth.value},(@1)")
    assert "FUNC CURR,(@1)" in commands
    if bandwidth.requires_remote_sense:
        assert sense_index < bandwidth_index
    else:
        assert bandwidth_index < sense_index


def test_standard_module_still_omits_bandwidth_command():
    assert ChannelSettings(1).scpi_commands(ChannelCapability(1, model="N6762A")) == [
        "VOLT:SENS:SOUR INT,(@1)"
    ]


# Exercise every numeric dataclass field of all nine shapes, including list
# elements and staircase counts. Use default (unbounded) level limits so +inf
# cannot be rejected merely by a finite module ceiling.
WAVEFORM_FIELDS = [
    pytest.param(cls, parameter.name, container,
                 id=f"{container}-{cls.__name__}-{parameter.name}")
    for cls in SHAPES.values()
    for parameter in fields(cls)
    if parameter.name != "bost"
    for container in ("waveform", "spec", "sequence")
    if container != "sequence" or cls is not ConstantDwellArb
]


@pytest.mark.parametrize("bad", NONFINITE)
@pytest.mark.parametrize("cls,parameter,container", WAVEFORM_FIELDS)
def test_waveform_numeric_parameters_are_finite(cls, parameter, container, bad):
    waveform = cls()
    old_value = getattr(waveform, parameter)
    setattr(waveform, parameter, [old_value[0], bad] if isinstance(old_value, list) else bad)
    model = waveform
    if container == "spec":
        model = ArbSpec(1, waveform)
    elif container == "sequence":
        model = ArbSequence(1, [SequenceStep(waveform)])
    with pytest.raises(ValueError):
        model.validate(ArbLimits())


@pytest.mark.parametrize("bad", NONFINITE)
@pytest.mark.parametrize("waveform", [StepArb(), ConstantDwellArb()])
def test_arb_spec_repeat_count_is_finite(waveform, bad):
    with pytest.raises(ValueError):
        ArbSpec(1, waveform, count=bad).validate()


@pytest.mark.parametrize("bad", NONFINITE)
def test_capacitance_is_finite(bad):
    with pytest.raises(ValueError):
        bandwidth_for_capacitance(bad)


@pytest.mark.parametrize("bad", NONFINITE)
@pytest.mark.parametrize("parameter", ["voltage", "current", "delay"])
def test_channel_function_parameters_are_finite(parameter, bad):
    with pytest.raises(ValueError):
        ChannelFunction(1, **{parameter: bad}).validate()


@pytest.mark.parametrize("bad", NONFINITE)
@pytest.mark.parametrize("parameter", ["rise", "fall"])
def test_output_delay_parameters_are_finite(parameter, bad):
    with pytest.raises(ValueError):
        OutputDelay(1, **{parameter: bad}).validate()


@pytest.mark.parametrize("bad", NONFINITE)
@pytest.mark.parametrize("operation", [round_to_grid, resolution_for, quantisation_error])
def test_delay_grid_parameters_are_finite(operation, bad):
    with pytest.raises(ValueError):
        operation(bad)


@pytest.mark.parametrize("bad", NONFINITE)
def test_output_delay_maximum_is_finite(bad):
    with pytest.raises(ValueError):
        OutputDelay(1).validate(maximum=bad)


@pytest.mark.parametrize("bad", NONFINITE)
@pytest.mark.parametrize("mode", ["output", "pending-waveform", "waveform"])
def test_resolved_delay_is_finite(mode, bad):
    kwargs = {}
    if mode == "pending-waveform":
        kwargs["runs_waveform"] = True
    elif mode == "waveform":
        kwargs["spec"] = ArbSpec(1, StepArb())
    with pytest.raises(ValueError):
        resolve_delay(1, bad, **kwargs)


@pytest.mark.parametrize("bad", NONFINITE)
@pytest.mark.parametrize("parameter", [
    "sample_interval", "points", "offset_points", "trigger_level",
    "voltage_range", "current_range",
])
def test_acquisition_parameters_are_finite(parameter, bad):
    with pytest.raises(ValueError):
        AcquireConfig([1], **{parameter: bad}).validate()


@pytest.mark.parametrize("bad", NONFINITE)
@pytest.mark.parametrize("waveform", [StepArb(), UserDefinedArb(), ConstantDwellArb(), SHAPES["SIN"]()])
@pytest.mark.parametrize("operation", ["waveform", "spec", "repeated-spec"])
def test_arb_delay_is_finite(operation, waveform, bad):
    with pytest.raises(ValueError):
        if operation == "waveform":
            delay_waveform(waveform, bad)
        else:
            delay_spec(ArbSpec(1, waveform, count=2 if operation == "repeated-spec" else 1), bad)


@pytest.mark.parametrize("bad", NONFINITE)
@pytest.mark.parametrize("parameter", ["level", "seconds"])
def test_hold_step_parameters_are_finite(parameter, bad):
    kwargs = {"level": 1.0, "seconds": 1.0, parameter: bad}
    with pytest.raises(ValueError):
        hold_step(**kwargs)


@pytest.mark.parametrize("bad", NONFINITE)
def test_delayed_spec_repeat_count_is_finite(bad):
    with pytest.raises(ValueError):
        delay_spec(ArbSpec(1, StepArb(), count=bad), 0.1)


@pytest.mark.parametrize("bad", NONFINITE)
def test_constant_dwell_delay_rejects_nonfinite_dwell_before_rounding(bad):
    with pytest.raises(ValueError):
        delay_waveform(ConstantDwellArb(dwell=bad), 0.1)


def test_finite_values_zero_segments_and_infinite_repeat_sentinel_still_work():
    for cls in SHAPES.values():
        cls().validate(ArbLimits())
    ExponentialArb(time=0).validate(ArbLimits())
    ArbSpec(1, StepArb(), count="INF").validate()
    ArbSequence(1, [SequenceStep(StepArb(), count="INF")], count="INF").validate()
    assert math.isinf(ArbLimits().level_max)
    assert round_to_grid(0) == 0
    OutputDelay(1).validate()
    AcquireConfig([1], offset_points=-1, trigger_level=-1).validate()

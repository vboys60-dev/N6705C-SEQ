"""Double-width modules leave gaps: two N6785A are channels 1 and 3."""
import pytest

from n6705c.core.fake import FakeN6705C
from n6705c.core.instrument import N6705C
from n6705c.core.session import Session


class _Real(FakeN6705C):
    """Missing model queries time out unless paired with an error query."""

    timeouts = 0

    def query(self, command):
        before = len(self.errors)
        reply = super().query(command)
        if (command.startswith("SYST:CHAN:MOD?") and ";:SYST:ERR?" not in command
                and len(self.errors) > before):
            self.timeouts += 1
            raise TimeoutError(command)
        return reply


@pytest.mark.parametrize("stale_error", [False, True])
def test_gapped_channels_are_found_and_switched_off(stale_error):
    fake = _Real(("N6785A", "", "N6785A", ""))
    if stale_error:
        fake.errors.append((-222, "old"))
    instrument = N6705C.from_transport(fake)
    assert instrument.channel_numbers == [1, 3]
    assert fake.timeouts == 0
    assert [cmd for cmd in fake.command_log if cmd.startswith("SYST:CHAN:MOD?")] == [
        f"SYST:CHAN:MOD? (@{channel});:SYST:ERR?" for channel in (1, 2, 3)
    ]
    instrument.all_outputs_off()
    assert "OUTP OFF,(@1,3)" in fake.command_log
    assert not fake.errors


@pytest.mark.parametrize("response,model", [
    ('"N6785A";+0,"No error"', "N6785A"),
    ('-222,"Data out of range"', ""),
    ('"";-222,"x"', ""),
    ('N6752A', "N6752A"),
    ('"N6785A";-222,"old"', "N6785A"),
])
def test_probe_model_response(response, model):
    class Reply(FakeN6705C):
        def query(self, command):
            if command == "SYST:CHAN:MOD? (@1);:SYST:ERR?":
                self.errors.append((-222, "remaining error"))
                return response
            return super().query(command)

    fake = Reply()
    capability = N6705C(Session(fake))._probe_channel(1)
    assert capability.model == model
    assert capability.present == bool(model)
    assert not fake.errors


def test_probe_model_query_failure_drains_errors():
    class Failing(FakeN6705C):
        def query(self, command):
            if command == "SYST:CHAN:MOD? (@1);:SYST:ERR?":
                self.errors.append((-222, "missing channel"))
                raise TimeoutError(command)
            return super().query(command)

    fake = Failing()
    assert not N6705C(Session(fake))._probe_channel(1).present
    assert not fake.errors

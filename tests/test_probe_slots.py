"""Double-width modules leave gaps: two N6785A are channels 1 and 3."""
from n6705c.core.fake import FakeN6705C
from n6705c.core.instrument import N6705C


class _Real(FakeN6705C):
    """Like hardware: querying a channel that does not exist also times out."""

    def query(self, command):
        before = len(self.errors)
        reply = super().query(command)
        if "SYST:CHAN" in command and len(self.errors) > before:
            raise TimeoutError(command)
        return reply


def test_gapped_channels_are_found_and_switched_off():
    fake = _Real(("N6785A", "", "N6785A", ""))
    instrument = N6705C.from_transport(fake)
    assert instrument.channel_numbers == [1, 3]
    instrument.all_outputs_off()
    assert "OUTP OFF,(@1,3)" in fake.command_log
    assert not fake.errors

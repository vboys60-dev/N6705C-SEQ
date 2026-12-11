import pytest

from n6705c.core.coupling import CouplingConfig
from n6705c.core.scpi import quote_string


def test_quote_string_doubles_quotes_and_rejects_control_chars():
    assert quote_string("internal:\\a.dlog") == '"internal:\\a.dlog"'
    assert quote_string('a"b') == '"a""b"'
    for bad in ("a\nb", "a\x00b", "a\rb"):
        with pytest.raises(ValueError):
            quote_string(bad)


def test_coupling_mode_must_be_canonical():
    with pytest.raises(ValueError):
        CouplingConfig(mode="AUTO;*RST", channels=[1, 2]).validate()


def test_fake_does_not_split_semicolons_inside_quoted_strings():
    from n6705c.core.fake import _UNIT_SPLIT

    assert _UNIT_SPLIT.split('A 1;B "x;OUTP ON;y";C') == ['A 1', 'B "x;OUTP ON;y"', 'C']
    assert _UNIT_SPLIT.split('B "a""b;c"') == ['B "a""b;c"']

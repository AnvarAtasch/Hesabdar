import pytest

from app.core.money import format_azn, parse_azn


@pytest.mark.parametrize(
    "text,expected",
    [("140", 14000), ("12,5", 1250), ("12.50", 1250), ("0.01", 1), (" 7 ", 700)],
)
def test_parse_ok(text, expected):
    assert parse_azn(text) == expected


@pytest.mark.parametrize("text", ["0", "-5", "abc", "1.234", "", "nan", "inf"])
def test_parse_rejects(text):
    with pytest.raises(ValueError):
        parse_azn(text)


@pytest.mark.parametrize(
    "qepik,expected",
    [(14000, "140 ₼"), (1250, "12.50 ₼"), (5, "0.05 ₼"), (0, "0 ₼"), (-500, "-5 ₼")],
)
def test_format(qepik, expected):
    assert format_azn(qepik) == expected

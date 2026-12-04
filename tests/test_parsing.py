import pytest

from app.core.parsing import ParseError, parse_money_command, parse_new_customer


def test_basic():
    c = parse_money_command("Fərid 140")
    assert (c.name, c.amount_qepik, c.note) == ("Fərid", 14000, "")


def test_note_with_sizes_is_not_money():
    c = parse_money_command("Fərid 140 2XL köynək, 3XL şalvar")
    assert c.amount_qepik == 14000
    assert c.note == "2XL köynək, 3XL şalvar"


def test_multiword_name_and_currency_word():
    c = parse_money_command("Fərid Məmmədov 12,5 manat kurtka")
    assert c.name == "Fərid Məmmədov"
    assert c.amount_qepik == 1250
    assert c.note == "kurtka"


def test_attached_currency():
    assert parse_money_command("Ali 50₼").amount_qepik == 5000
    assert parse_money_command("Ali 50azn").amount_qepik == 5000


def test_size_m_is_kept_in_note():
    assert parse_money_command("Ali 50 M köynək").note == "M köynək"


@pytest.mark.parametrize(
    "args,code",
    [("", "empty"), ("Fərid", "no_amount"), ("140 Fərid", "no_name"), ("Fərid 0", "bad_amount")],
)
def test_errors(args, code):
    with pytest.raises(ParseError) as exc:
        parse_money_command(args)
    assert exc.value.code == code


def test_new_customer():
    c = parse_new_customer("Fərid Məmmədov +994501234567")
    assert (c.name, c.phone) == ("Fərid Məmmədov", "+994501234567")
    assert parse_new_customer("Fərid").phone is None

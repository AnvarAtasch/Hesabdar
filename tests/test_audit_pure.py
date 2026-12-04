"""Audit regressions that need no database (run in every `pytest`, even without Postgres)."""
from __future__ import annotations

import pytest

from app.core.money import MAX_AMOUNT_QEPIK, parse_azn
from app.core.parsing import ParseError, parse_money_command
from app.db.session import make_session_factory


def test_F7_parser_rejects_amounts_beyond_the_limit():
    with pytest.raises(ParseError) as exc:
        parse_money_command("Ali 92233720368547758.08")
    assert exc.value.code == "bad_amount"
    assert parse_azn(str(MAX_AMOUNT_QEPIK // 100)) == MAX_AMOUNT_QEPIK - MAX_AMOUNT_QEPIK % 100
    with pytest.raises(ValueError):
        parse_azn(str(MAX_AMOUNT_QEPIK // 100 + 1))


def test_F7_long_fraction_is_not_rounded_away():
    with pytest.raises(ValueError):
        parse_azn("1.00000000000000000000000000001")
    with pytest.raises(ValueError):
        parse_azn("1e3")


def test_F7_malformed_number_before_the_amount_is_an_error_not_part_of_the_name():
    with pytest.raises(ParseError) as exc:
        parse_money_command("Ali 12.345 2 items")
    assert exc.value.code == "bad_amount"


def test_S5_sql_errors_do_not_carry_customer_data():
    engine, _ = make_session_factory("postgresql+asyncpg://u:p@localhost/db")
    assert engine.sync_engine.hide_parameters is True


def test_A1_every_chunk_fits_in_a_telegram_message():
    from app.adapters.telegram.render import chunk_lines

    text_ = "short\n" + "y" * 10_000 + "\nend"
    assert all(len(c) <= 4096 for c in chunk_lines(text_))
    assert "".join(chunk_lines(text_)).replace("\n", "") == text_.replace("\n", "")


def test_config_rejects_nonsense_day_counts():
    from pydantic import ValidationError

    from app.config import Settings

    for bad in ({"default_due_days": -1}, {"stale_days": 0}, {"timezone": "Mars/Base"}):
        with pytest.raises(ValidationError):
            Settings(bot_token="1:x", database_url="x", **bad)


def test_config_builds_database_url_safely_from_parts():
    from sqlalchemy.engine import make_url

    from app.config import Settings

    s = Settings(bot_token="1:x", db_host="postgres", db_user="nisye_app",
                 db_password="p@ss:w/rd#1", db_name="nisye")
    url = make_url(s.database_url)
    assert (url.host, url.username, url.password, url.database) == (
        "postgres", "nisye_app", "p@ss:w/rd#1", "nisye")

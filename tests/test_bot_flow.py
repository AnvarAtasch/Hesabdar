"""End-to-end through aiogram's real dispatcher with a fake Telegram transport:
commands and button taps go in, the bot's replies and the database state come out."""
from __future__ import annotations


import pytest

from app.db import repos
from tests.harness import STRANGER, make_harness, rand_name

pytestmark = pytest.mark.db


@pytest.fixture
async def h(session_factory):
    return await make_harness(session_factory)


async def test_full_debt_payment_undo_flow(h):
    name = rand_name()
    await h.say(f"/borc {name} 140 2XL köynək, 3XL şalvar")
    assert "yeni müştəri" in h.tg.last_text() and "140 ₼" in h.tg.last_text()
    ok = next(b for b in h.tg.last_buttons() if b.startswith("ok:"))

    await h.tap(ok)
    assert "borcludur" in h.tg.last_text() and "140 ₼" in h.tg.last_text()

    await h.tap(ok)  # double tap must not save twice
    async with h.factory() as s:
        (customer,) = await repos.list_customers(s, h.shop_id)
        assert len(await repos.entries_for_customer(s, h.shop_id, customer.id)) == 1

    await h.say(f"/odenis {name} 40")
    await h.tap(next(b for b in h.tg.last_buttons() if b.startswith("ok:")))
    assert "hələ də borcludur" in h.tg.last_text() and "100 ₼" in h.tg.last_text()

    await h.say(f"/kim {name}")
    assert "100 ₼" in h.tg.last_text() and "2XL köynək" in h.tg.last_text()

    await h.say("/siyahi")
    assert name in h.tg.last_text()

    await h.say("/sil")
    assert "ödəniş" in h.tg.last_text() and "40 ₼" in h.tg.last_text()
    await h.tap(next(b for b in h.tg.last_buttons() if b.startswith("undo:")))
    assert "Ləğv edildi" in h.tg.last_text()

    await h.say(f"/kim {name}")
    assert "140 ₼" in h.tg.last_text()


async def test_cancel_saves_nothing(h):
    name = rand_name()
    await h.say(f"/borc {name} 50")
    await h.tap(next(b for b in h.tg.last_buttons() if b.startswith("no:")))
    assert h.tg.last_text() == "Ləğv edildi."
    async with h.factory() as s:
        assert await repos.list_customers(s, h.shop_id) == []


async def test_two_customers_with_same_first_name_need_a_choice(h):
    await h.say("/yeni Fərid Məmmədov +994501234567")
    await h.say("/yeni Fərid Əliyev")
    await h.say("/borc Fərid 70 şalvar")
    assert "hansı müştəri" in h.tg.last_text()
    pick = [b for b in h.tg.last_buttons() if b.startswith("pick:")]
    assert len(pick) == 2
    await h.tap(pick[0])
    assert "70 ₼" in h.tg.last_text() and "Yazılsın" in h.tg.last_text()
    await h.tap(next(b for b in h.tg.last_buttons() if b.startswith("ok:")))
    assert "borcludur" in h.tg.last_text()


async def test_payment_for_unknown_customer_is_not_created(h):
    await h.say(f"/odenis {rand_name()} 10")
    assert "tapılmadı" in h.tg.last_text()
    async with h.factory() as s:
        assert await repos.list_customers(s, h.shop_id) == []


async def test_bad_input_shows_usage(h):
    await h.say("/borc")
    assert "Format: /borc" in h.tg.last_text()
    await h.say("/borc Fərid 0")
    assert "Məbləğ düzgün deyil" in h.tg.last_text()


async def test_stranger_is_refused_and_sees_no_data(h):
    await h.say("/yeni Gizli Müştəri")
    await h.say("/siyahi", uid=STRANGER)
    assert h.tg.last_text() == "Bu bot şəxsi istifadə üçündür."
    await h.say("/kim Gizli", uid=STRANGER)
    assert "Gizli" not in h.tg.last_text()
    await h.tap("who:1", uid=STRANGER)  # a stranger cannot use buttons either
    assert "Gizli" not in h.tg.last_text()


async def test_user_text_is_html_escaped(h):
    await h.say("/yeni <b>x</b>")
    assert "&lt;b&gt;x&lt;/b&gt;" in h.tg.last_text()
    assert "<b>x</b>" not in h.tg.last_text()

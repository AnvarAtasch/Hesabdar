import random
import string
from datetime import date, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app import service
from app.config import Settings
from app.core.ledger import DEBT, PAYMENT
from app.db import repos
from app.db.tables import Shop

pytestmark = pytest.mark.db

TZ = ZoneInfo("Asia/Baku")
TODAY = date(2026, 12, 2)


def rand_name() -> str:
    return "".join(random.choices(string.ascii_lowercase, k=9)).title()


async def new_shop(session_factory, owners="111") -> int:
    settings = Settings(bot_token="1:x", database_url="x", owner_tg_ids=owners)
    async with session_factory() as s, s.begin():
        shop = Shop(name=f"shop-{rand_name()}")
        s.add(shop)
        await s.flush()
        from app.db.tables import User

        for tg in settings.owner_ids:
            s.add(User(shop_id=shop.id, tg_user_id=tg + random.randint(10**6, 10**9), role="owner"))
        return shop.id


async def save(session_factory, shop_id, kind, amount, *, customer_id=None, new_name=None, today=TODAY, note=""):
    async with session_factory() as s, s.begin():
        return await service.save_entry(
            s, shop_id=shop_id, user_id=None, kind=kind, amount_qepik=amount, note=note,
            customer_id=customer_id, new_customer_name=new_name, due_days=30,
            today=today, tz=TZ, stale_days=60,
        )


async def test_debt_creates_customer_and_due_date(session_factory):
    shop = await new_shop(session_factory)
    r = await save(session_factory, shop, DEBT, 14000, new_name="Fərid", note="2XL köynək")
    assert r.status.balance_qepik == 14000
    assert r.status.open_debts[0].due_date == TODAY + timedelta(days=30)
    async with session_factory() as s:
        rows = await repos.entries_for_customer(s, shop, r.customer.id)
    assert rows[0].note == "2XL köynək" and rows[0].created_at is not None


async def test_payment_reduces_balance_and_can_clear(session_factory):
    shop = await new_shop(session_factory)
    r = await save(session_factory, shop, DEBT, 14000, new_name=rand_name())
    r = await save(session_factory, shop, PAYMENT, 5000, customer_id=r.customer.id)
    assert r.status.balance_qepik == 9000
    r = await save(session_factory, shop, PAYMENT, 9000, customer_id=r.customer.id)
    assert r.status.balance_qepik == 0


async def test_overdue_appears_after_due_date(session_factory):
    shop = await new_shop(session_factory)
    r = await save(session_factory, shop, DEBT, 10000, new_name=rand_name())
    async with session_factory() as s:
        later = TODAY + timedelta(days=40)
        rows = await service.overview(s, shop, today=later, tz=TZ, stale_days=60)
    (_, status), = rows
    assert status.is_overdue and status.days_overdue == 10


async def test_undo_appends_a_reversal_and_restores_balance(session_factory):
    shop = await new_shop(session_factory)
    r = await save(session_factory, shop, DEBT, 14000, new_name=rand_name())
    async with session_factory() as s:
        entry, _ = await service.last_undoable(s, shop)
    async with session_factory() as s, s.begin():
        await service.undo_entry(s, shop_id=shop, user_id=None, entry_id=entry.id)
    async with session_factory() as s:
        _, status, rows = await service.customer_status(
            s, shop, r.customer.id, today=TODAY, tz=TZ, stale_days=60
        )
        assert await service.last_undoable(s, shop) is None
    assert status.balance_qepik == 0
    assert len(rows) == 2  # the original is still there: history is never erased


async def test_second_undo_is_rejected(session_factory):
    shop = await new_shop(session_factory)
    await save(session_factory, shop, DEBT, 100, new_name=rand_name())
    async with session_factory() as s:
        entry, _ = await service.last_undoable(s, shop)
    async with session_factory() as s, s.begin():
        await service.undo_entry(s, shop_id=shop, user_id=None, entry_id=entry.id)
    with pytest.raises(service.AlreadyReversed):
        async with session_factory() as s, s.begin():
            await service.undo_entry(s, shop_id=shop, user_id=None, entry_id=entry.id)


async def test_database_refuses_to_edit_or_delete_history(session_factory):
    shop = await new_shop(session_factory)
    await save(session_factory, shop, DEBT, 100, new_name=rand_name())
    for statement in (
        f"UPDATE entries SET amount_qepik = 1 WHERE shop_id = {shop}",
        f"DELETE FROM entries WHERE shop_id = {shop}",
        "TRUNCATE entries",
    ):
        with pytest.raises(DBAPIError, match="append-only"):
            async with session_factory() as s, s.begin():
                await s.execute(text(statement))


async def test_database_rejects_inconsistent_rows(session_factory):
    shop = await new_shop(session_factory)
    r = await save(session_factory, shop, DEBT, 100, new_name=rand_name())
    for kind, amount, due in (("debt", 100, None), ("payment", 100, TODAY), ("payment", 0, None)):
        with pytest.raises(DBAPIError):
            async with session_factory() as s, s.begin():
                await repos.add_entry(s, shop_id=shop, customer_id=r.customer.id, kind=kind,
                                      amount_qepik=amount, due_date=due)


async def test_shops_cannot_see_each_other(session_factory):
    a, b = await new_shop(session_factory), await new_shop(session_factory)
    r = await save(session_factory, a, DEBT, 100, new_name=rand_name())
    async with session_factory() as s:
        assert await repos.get_customer(s, b, r.customer.id) is None
        assert await repos.list_customers(s, b) == []
        assert (await service.overview(s, b, today=TODAY, tz=TZ, stale_days=60)) == []
    with pytest.raises(LookupError):
        await save(session_factory, b, PAYMENT, 50, customer_id=r.customer.id)

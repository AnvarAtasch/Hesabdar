"""Regression tests for the M1 audit findings (audit/GRILL_REPORT.md, 3 Dec 2026).
Each test is named after its finding id and failed on the audited snapshot."""
from __future__ import annotations

import asyncio
import random
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app import service
from app.core.ledger import DEBT, PAYMENT
from app.core.money import MAX_AMOUNT_QEPIK
from app.db import repos
from app.db.session import make_session_factory
from app.db.tables import Customer, Entry, Shop, User
from tests.harness import TZ, make_harness, rand_name

pytestmark = pytest.mark.db

TODAY = date(2026, 12, 2)


@pytest.fixture
async def h(session_factory):
    return await make_harness(session_factory)


@pytest.fixture
async def h2(session_factory):
    return await make_harness(session_factory, n_owners=2)


async def customers_named(h, name_part: str) -> list[Customer]:
    async with h.factory() as s:
        return [c for c in await repos.list_customers(s, h.shop_id) if name_part in c.name]


async def entries_of(h, customer_id: int) -> list[Entry]:
    async with h.factory() as s:
        return await repos.entries_for_customer(s, h.shop_id, customer_id)


async def wait_until(cond, timeout=3.0):
    for _ in range(int(timeout / 0.01)):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


# ---- F1: what the card shows is what gets booked ------------------------------------

async def test_F1_reordered_picker_edits_book_the_customer_on_screen(h):
    tag = rand_name()
    await h.say(f"/yeni {tag} Alpha")
    await h.say(f"/yeni {tag} Beta")
    await h.say(f"/borc {tag} 1")
    picks = [b for b in h.tg.last_buttons() if b.startswith("pick:")]
    assert len(picks) == 2

    gate = asyncio.Event()
    h.tg.hold_edits.append(gate)  # the first pick's card edit is delayed in the network
    first = asyncio.create_task(h.tap(picks[0]))
    await wait_until(lambda: not h.tg.hold_edits)
    await h.tap(picks[1])
    gate.set()
    await first

    card = h.tg.visible()
    await h.tap(h.tg.button("ok:", h.tg.visible_buttons()))

    booked = [c for c in await customers_named(h, tag) if await entries_of(h, c.id)]
    assert len(booked) == 1
    assert booked[0].name in card.text, "the save booked a different customer than the card showed"


# ---- F2: save / cancel / retry have one truthful outcome ----------------------------

async def test_F2_cancel_after_save_keeps_the_receipt(h):
    name = rand_name()
    await h.say(f"/borc {name} 5")
    ok, no = h.tg.button("ok:"), h.tg.button("no:")
    await h.tap(ok)
    receipt = h.tg.last_text()
    await h.tap(no)
    assert h.tg.last_text() == receipt
    assert "Ləğv edildi." not in h.tg.texts()
    (c,) = await customers_named(h, name)
    assert len(await entries_of(h, c.id)) == 1


async def test_F2_failed_save_can_be_retried(h, monkeypatch):
    name = rand_name()
    await h.say(f"/borc {name} 6")
    ok = h.tg.button("ok:")
    real, calls = repos.add_entry, {"n": 0}

    async def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("database went away")
        return await real(*a, **k)

    monkeypatch.setattr(repos, "add_entry", flaky)
    await h.tap(ok)
    assert any("Xəta" in a for a in h.tg.alerts())
    assert await customers_named(h, name) == []  # rolled back, customer too

    await h.tap(ok)  # same card, second try
    assert "borcludur" in h.tg.last_text()
    (c,) = await customers_named(h, name)
    assert len(await entries_of(h, c.id)) == 1


async def test_F2_lost_receipt_is_replayed_after_restart_without_double_booking(h):
    name = rand_name()
    await h.say(f"/borc {name} 7")
    ok = h.tg.button("ok:")
    h.tg.fail_next_edit = True
    await h.tap(ok)  # committed, but the receipt never reached the phone
    h.start()        # bot restarts: in-memory drafts are gone
    await h.tap(ok)
    assert "borcludur" in h.tg.last_text() and "7 ₼" in h.tg.last_text()
    (c,) = await customers_named(h, name)
    assert len(await entries_of(h, c.id)) == 1


async def test_F2_simultaneous_double_tap_books_once(h):
    name = rand_name()
    await h.say(f"/borc {name} 8")
    ok = h.tg.button("ok:")
    await asyncio.gather(h.tap(ok), h.tap(ok), h.tap(ok))
    (c,) = await customers_named(h, name)
    assert len(await entries_of(h, c.id)) == 1


async def test_F2_other_owner_cannot_cancel_my_card(h2):
    name = rand_name()
    await h2.say(f"/borc {name} 9")
    ok, no = h2.tg.button("ok:"), h2.tg.button("no:")
    await h2.tap(no, uid=h2.owners[1])
    assert any("sizin üçün deyil" in a for a in h2.tg.alerts())
    await h2.tap(ok)
    assert "borcludur" in h2.tg.last_text()


# ---- F4: the due date on the card is the due date saved ----------------------------

async def test_F4_due_date_shown_before_midnight_is_kept_after_midnight(h):
    name = rand_name()
    h.now = datetime(2026, 12, 2, 19, 59, tzinfo=timezone.utc)  # 23:59 in Baku
    await h.say(f"/borc {name} 3")
    assert "01.01.2027" in h.tg.last_text()
    h.now = datetime(2026, 12, 2, 20, 1, tzinfo=timezone.utc)   # 00:01 next day in Baku
    await h.tap(h.tg.button("ok:"))
    (c,) = await customers_named(h, name)
    (e,) = await entries_of(h, c.id)
    assert e.due_date == date(2027, 1, 1)


# ---- F3: one real person does not become two accounts ------------------------------

async def test_F3_two_pending_sales_to_a_new_name_end_on_one_account(h):
    name = rand_name()
    await h.say(f"/borc {name} 1")
    ok1 = h.tg.button("ok:")
    await h.say(f"/borc {name} 2")
    ok2 = h.tg.button("ok:")
    await h.tap(ok1)
    await h.tap(ok2)
    assert "hansı müştəri" in h.tg.last_text()  # asks instead of silently creating a twin
    assert len(await customers_named(h, name)) == 1

    await h.tap(h.tg.button("pick:"))
    await h.tap(h.tg.button("ok:"))
    (c,) = await customers_named(h, name)
    assert sum(e.amount_qepik for e in await entries_of(h, c.id)) == 300


async def test_F3_a_genuine_namesake_can_still_be_created_explicitly(h):
    name = rand_name()
    await h.say(f"/borc {name} 1")
    ok1 = h.tg.button("ok:")
    await h.say(f"/borc {name} 2")
    ok2 = h.tg.button("ok:")
    await h.tap(ok1)
    await h.tap(ok2)
    await h.tap(h.tg.button("new:"))
    await h.tap(h.tg.button("ok:"))
    assert len(await customers_named(h, name)) == 2


# ---- F5 / A2 / undo card ------------------------------------------------------------

async def _save(factory, shop_id, kind, amount, **kw):
    async with factory() as s, s.begin():
        return await service.save_entry(
            s, shop_id=shop_id, user_id=None, kind=kind, amount_qepik=amount,
            note=kw.pop("note", ""), due_days=30, today=TODAY, tz=TZ, stale_days=60, **kw)


async def test_F5_undo_finds_the_live_entry_behind_many_reversed_ones(h):
    first = await _save(h.factory, h.shop_id, DEBT, 100, new_customer_name=rand_name())
    cid = first.customer.id
    newer = []
    for _ in range(100):
        r = await _save(h.factory, h.shop_id, DEBT, 1, customer_id=cid)
        newer.append(r.entry.id)
    for entry_id in newer:
        async with h.factory() as s, s.begin():
            await service.undo_entry(s, shop_id=h.shop_id, user_id=None, entry_id=entry_id)
    async with h.factory() as s:
        found = await service.last_undoable(s, h.shop_id)
    assert found is not None and found[0].id == first.entry.id


async def test_A2_unrelated_failure_is_not_reported_as_already_reversed(h):
    r = await _save(h.factory, h.shop_id, DEBT, 100, new_customer_name=rand_name())
    with pytest.raises(Exception) as exc:
        async with h.factory() as s, s.begin():
            await service.undo_entry(s, shop_id=h.shop_id, user_id=2_000_000_000, entry_id=r.entry.id)
    assert not isinstance(exc.value, service.AlreadyReversed)


async def test_undo_card_is_dead_after_keep(h):
    name = rand_name()
    await h.say(f"/borc {name} 4")
    await h.tap(h.tg.button("ok:"))
    await h.say("/sil")
    undo, keep = h.tg.button("undo:"), h.tg.button("keep")
    await h.tap(keep)
    await h.tap(undo)  # a late tap on the same card
    (c,) = await customers_named(h, name)
    assert len(await entries_of(h, c.id)) == 1  # nothing reversed


async def test_old_undo_card_reverses_exactly_the_entry_it_showed(h):
    name = rand_name()
    await h.say(f"/borc {name} 4")
    await h.tap(h.tg.button("ok:"))
    await h.say("/sil")
    undo = h.tg.button("undo:")
    await h.say(f"/borc {name} 5")
    await h.tap(h.tg.button("ok:"))
    await h.tap(undo)
    await h.say(f"/kim {name}")
    assert "Borc: <b>5 ₼</b>" in h.tg.last_text()


# ---- F6: receipts tell the truth ----------------------------------------------------

async def test_F6_sale_against_credit_does_not_say_owes_minus(h):
    name = rand_name()
    await h.say(f"/yeni {name}")
    await h.say(f"/odenis {name} 10")
    await h.tap(h.tg.button("ok:"))
    await h.say(f"/borc {name} 4.50")
    await h.tap(h.tg.button("ok:"))
    receipt = h.tg.last_text()
    assert "-" not in receipt and "5.50 ₼" in receipt and "avans" in receipt.lower()


async def test_F6_overlapping_writes_get_receipts_that_reconcile(h):
    r0 = await _save(h.factory, h.shop_id, DEBT, 100, new_customer_name=rand_name())
    cid = r0.customer.id
    async with h.factory() as s1:
        async with s1.begin():
            r1 = await service.save_entry(
                s1, shop_id=h.shop_id, user_id=None, kind=DEBT, amount_qepik=200, note="",
                customer_id=cid, due_days=30, today=TODAY, tz=TZ, stale_days=60)
            second = asyncio.create_task(_save(h.factory, h.shop_id, PAYMENT, 50, customer_id=cid))
            await asyncio.sleep(0.3)
            assert not second.done(), "second writer did not wait for the first"
    r2 = await second
    assert (r1.status.balance_qepik, r2.status.balance_qepik) == (300, 250)


# ---- F7: amounts ---------------------------------------------------------------------


@pytest.mark.parametrize("bad", [1.9, Decimal("100.9"), True, 0, -5, MAX_AMOUNT_QEPIK + 1, "100"])
async def test_F7_service_rejects_non_integer_or_out_of_range_amounts(h, bad):
    with pytest.raises(ValueError):
        await _save(h.factory, h.shop_id, DEBT, bad, new_customer_name=rand_name())


async def test_F7_largest_allowed_amount_round_trips(h):
    r = await _save(h.factory, h.shop_id, DEBT, MAX_AMOUNT_QEPIK, new_customer_name=rand_name())
    assert r.status.balance_qepik == MAX_AMOUNT_QEPIK


# ---- S1: ledger data never goes to a group chat ------------------------------------

async def test_S1_owner_command_in_a_group_gets_no_ledger_reply(h):
    name = rand_name()
    await h.say(f"/yeni {name} +994501234567")
    before = len(h.tg.calls)
    for cmd in ("/siyahi", "/gecikmis", f"/kim {name}", f"/borc {name} 5", "/sil"):
        await h.say(cmd, chat_type="group")
    await h.tap("who:1", chat_type="supergroup")
    leaked = [c for c in h.tg.calls[before:] if getattr(c, "chat_id", None) == -100123]
    assert leaked == []
    assert all(name not in (getattr(c, "text", "") or "") for c in h.tg.calls[before:])


# ---- S2: one bot process = exactly one shop ----------------------------------------

async def test_S2_bootstrap_is_idempotent_on_a_fresh_database(fresh_db_url):
    from app.config import Settings

    engine, factory = make_session_factory(fresh_db_url)
    settings = Settings(bot_token="1:x", database_url="x", owner_tg_ids="123456789")
    try:
        async with factory() as s, s.begin():
            first = await repos.ensure_shop(s, settings)
        async with factory() as s, s.begin():
            second = await repos.ensure_shop(s, settings)
        assert first == second
    finally:
        await engine.dispose()


async def test_S2_bootstrap_refuses_a_database_with_two_shops(fresh_db_url):
    from app.config import Settings

    engine, factory = make_session_factory(fresh_db_url)
    try:
        async with factory() as s, s.begin():
            s.add_all([Shop(name="A"), Shop(name="B")])
        settings = Settings(bot_token="1:x", database_url="x", owner_tg_ids="123456789")
        with pytest.raises(RuntimeError, match="2 shops"):
            async with factory() as s, s.begin():
                await repos.ensure_shop(s, settings)
    finally:
        await engine.dispose()


async def test_S2_simultaneous_first_starts_create_one_shop(fresh_db_url):
    from app.config import Settings

    engine, factory = make_session_factory(fresh_db_url)
    settings = Settings(bot_token="1:x", database_url="x", owner_tg_ids="123456789")

    async def boot():
        async with factory() as s, s.begin():
            return await repos.ensure_shop(s, settings)

    try:
        ids = await asyncio.gather(boot(), boot(), boot())
        async with factory() as s:
            count = (await s.execute(select(func.count()).select_from(Shop))).scalar_one()
        assert count == 1 and len(set(ids)) == 1
    finally:
        await engine.dispose()


# ---- S3: the database itself refuses inconsistent rows -----------------------------

async def _two_shops(factory):
    async with factory() as s, s.begin():
        a, b = Shop(name="A"), Shop(name="B")
        s.add_all([a, b])
        await s.flush()
        ca, cb = Customer(shop_id=a.id, name="ca"), Customer(shop_id=b.id, name="cb")
        ub = User(shop_id=b.id, tg_user_id=random.randint(10**10, 10**11))
        s.add_all([ca, cb, ub])
        await s.flush()
        return a.id, b.id, ca.id, cb.id, ub.id


async def _insert(factory, **values):
    cols = ", ".join(values)
    params = ", ".join(f":{k}" for k in values)
    async with factory() as s, s.begin():
        return (await s.execute(text(f"INSERT INTO entries ({cols}) VALUES ({params}) RETURNING id"),
                                values)).scalar_one()


async def test_S3_entry_cannot_point_at_another_shops_customer_or_user(session_factory):
    a, b, ca, cb, ub = await _two_shops(session_factory)
    with pytest.raises(IntegrityError):
        await _insert(session_factory, shop_id=a, customer_id=cb, kind="payment", amount_qepik=1)
    with pytest.raises(IntegrityError):
        await _insert(session_factory, shop_id=a, customer_id=ca, kind="payment", amount_qepik=1,
                      created_by=ub)


async def test_S3_reversal_must_match_its_original(session_factory):
    a, b, ca, cb, ub = await _two_shops(session_factory)
    async with session_factory() as s, s.begin():
        ca2 = Customer(shop_id=a, name="ca2")
        s.add(ca2)
        await s.flush()
        ca2 = ca2.id
    debt = await _insert(session_factory, shop_id=a, customer_id=ca, kind="debt", amount_qepik=500,
                         due_date=TODAY)
    bad = [
        dict(shop_id=a, customer_id=ca, kind="reversal", amount_qepik=499, reverses_id=debt),
        dict(shop_id=a, customer_id=ca2, kind="reversal", amount_qepik=500, reverses_id=debt),
    ]
    for row in bad:
        with pytest.raises(DBAPIError):
            await _insert(session_factory, **row)
    rev = await _insert(session_factory, shop_id=a, customer_id=ca, kind="reversal",
                        amount_qepik=500, reverses_id=debt)
    with pytest.raises(DBAPIError):  # a reversal of a reversal
        await _insert(session_factory, shop_id=a, customer_id=ca, kind="reversal",
                      amount_qepik=500, reverses_id=rev)


# ---- S5 / A1 / config ---------------------------------------------------------------


async def test_A1_overlong_note_is_refused_not_stored(h):
    name = rand_name()
    await h.say(f"/borc {name} 5 " + "x" * 600)
    assert "uzundur" in h.tg.last_text()
    assert await customers_named(h, name) == []




# ---- V2 verification findings (audit/V2_VERIFICATION.md) ----------------------------

async def _late_and_early(h, early_amount, late_amount, due):
    """Transaction L starts first (like the actor lookup) but posts last; E starts later,
    posts and commits in between. Returns (early_result, late_result)."""
    r0 = await _save(h.factory, h.shop_id, DEBT, 1, new_customer_name=rand_name())
    cid = r0.customer.id
    async with h.factory() as s1:
        async with s1.begin():
            await s1.execute(text("SELECT 1"))  # L's transaction (and now()) begins here
            await asyncio.sleep(0.05)
            early = await _save(h.factory, h.shop_id, DEBT, early_amount, customer_id=cid,
                                due_date=due)
            late = await service.save_entry(
                s1, shop_id=h.shop_id, user_id=None, kind=DEBT, amount_qepik=late_amount, note="",
                customer_id=cid, due_date=due, today=TODAY, tz=TZ, stale_days=60)
    return cid, early, late


async def test_V2_last_posted_entry_is_the_one_committed_last(h):
    _, early, late = await _late_and_early(h, 100, 200, date(2027, 1, 1))
    async with h.factory() as s:
        found = await service.last_undoable(s, h.shop_id)
    assert found is not None and found[0].id == late.entry.id


async def test_V2_equal_due_dates_settle_in_posting_order(h):
    cid, early, late = await _late_and_early(h, 100, 200, date(2027, 1, 1))
    r = await _save(h.factory, h.shop_id, PAYMENT, 101, customer_id=cid)  # pays the 1 + early 100
    remaining = {d.entry_id: d.remaining_qepik for d in r.status.open_debts}
    assert remaining == {late.entry.id: 200}


async def test_V2_replayed_receipt_shows_the_balance_of_that_sale(h):
    name = rand_name()
    await h.say(f"/borc {name} 10")
    ok = h.tg.button("ok:")
    await h.tap(ok)
    assert "10 ₼" in h.tg.last_text()
    await h.say(f"/odenis {name} 6")
    await h.tap(h.tg.button("ok:"))
    h.start()  # restart: the receipt can only come from the database now
    await h.tap(ok)
    assert "10 ₼" in h.tg.last_text() and "4 ₼" not in h.tg.last_text()


async def test_V2_long_unknown_kim_query_is_refused_and_fits(h):
    await h.say("/kim " + "q" * 2100)
    sent = [t for t in h.tg.texts()]
    assert all(len(t) <= 4096 for t in sent)
    assert "uzundur" in h.tg.last_text()


async def test_V2_bootstrap_refuses_a_single_shop_belonging_to_other_owners(fresh_db_url):
    from app.config import Settings

    engine, factory = make_session_factory(fresh_db_url)
    try:
        async with factory() as s, s.begin():
            shop = Shop(name="someone else's shop")
            s.add(shop)
            await s.flush()
            s.add(User(shop_id=shop.id, tg_user_id=111111111))
        with pytest.raises(RuntimeError, match="none of OWNER_TG_IDS"):
            async with factory() as s, s.begin():
                await repos.ensure_shop(s, Settings(bot_token="1:x", database_url="x",
                                                    owner_tg_ids="222222222"))
        async with factory() as s, s.begin():  # one known owner present: a second may be added
            await repos.ensure_shop(s, Settings(bot_token="1:x", database_url="x",
                                                owner_tg_ids="111111111,222222222"))
        async with factory() as s:
            ids = {u.tg_user_id for u in (await s.execute(select(User))).scalars()}
        assert ids == {111111111, 222222222}
    finally:
        await engine.dispose()


# ---- V3 verification findings -----------------------------------------------------

async def _shop_with(factory, *users: tuple[int, str]) -> None:
    async with factory() as s, s.begin():
        shop = Shop(name="restored shop")
        s.add(shop)
        await s.flush()
        for tg, role in users:
            s.add(User(shop_id=shop.id, tg_user_id=tg, role=role))


def _settings(ids: str):
    from app.config import Settings
    return Settings(bot_token="1:x", database_url="x", owner_tg_ids=ids)


@pytest.mark.parametrize("ids", ["333333333", "333333333,444444444"])
async def test_V3_S2_matching_only_a_staff_member_is_refused(fresh_db_url, ids):
    engine, factory = make_session_factory(fresh_db_url)
    try:
        await _shop_with(factory, (111111111, "owner"), (333333333, "staff"))
        with pytest.raises(RuntimeError, match="OWNER_TG_IDS"):
            async with factory() as s, s.begin():
                await repos.ensure_shop(s, _settings(ids))
        async with factory() as s:  # nothing was added or promoted
            rows = {(u.tg_user_id, u.role) for u in (await s.execute(select(User))).scalars()}
        assert rows == {(111111111, "owner"), (333333333, "staff")}
    finally:
        await engine.dispose()


async def test_V3_S2_staff_listed_as_owner_is_refused_even_next_to_the_owner(fresh_db_url):
    """The bot gives everyone in OWNER_TG_IDS full access; a staff member there would be a
    silent promotion. Refuse and let the owner decide explicitly."""
    engine, factory = make_session_factory(fresh_db_url)
    try:
        await _shop_with(factory, (111111111, "owner"), (333333333, "staff"))
        with pytest.raises(RuntimeError, match="staff"):
            async with factory() as s, s.begin():
                await repos.ensure_shop(s, _settings("111111111,333333333"))
    finally:
        await engine.dispose()


async def test_V3_S2_shop_with_staff_but_no_owner_is_refused(fresh_db_url):
    engine, factory = make_session_factory(fresh_db_url)
    try:
        await _shop_with(factory, (333333333, "staff"))
        with pytest.raises(RuntimeError, match="OWNER_TG_IDS"):
            async with factory() as s, s.begin():
                await repos.ensure_shop(s, _settings("555555555"))
    finally:
        await engine.dispose()


async def test_V3_S2_real_owner_match_still_adds_a_second_owner(fresh_db_url):
    engine, factory = make_session_factory(fresh_db_url)
    try:
        await _shop_with(factory, (111111111, "owner"), (333333333, "staff"))
        async with factory() as s, s.begin():
            await repos.ensure_shop(s, _settings("111111111,222222222"))
        async with factory() as s:
            rows = {(u.tg_user_id, u.role) for u in (await s.execute(select(User))).scalars()}
        assert rows == {(111111111, "owner"), (222222222, "owner"), (333333333, "staff")}
    finally:
        await engine.dispose()

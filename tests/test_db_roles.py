"""The production database roles, created by the real init script in the production order
(roles first, then migrations as the owner), then exercised as the bot and as the backup job."""
from __future__ import annotations

import os
import random
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app import service
from app.config import Settings
from app.core.ledger import DEBT
from app.db import repos
from app.db.session import make_session_factory

pytestmark = [
    pytest.mark.db,
    pytest.mark.skipif(shutil.which("psql") is None, reason="psql not installed"),
]

ROOT = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Asia/Baku")


def role_script_env(base, database: str) -> dict[str, str]:
    """Environment for scripts/db/10-roles.sh; the password comes from TEST_DATABASE_URL only."""
    env = {**os.environ, "PGHOST": base.host or "127.0.0.1", "PGPORT": str(base.port or 5432),
           "POSTGRES_USER": base.username, "POSTGRES_DB": database,
           "APP_DB_PASSWORD": "app-secret", "BACKUP_DB_PASSWORD": "backup-secret",
           "ROLES_SQL": str(ROOT / "scripts/db/roles.psql")}
    if base.password:
        env["PGPASSWORD"] = base.password
    return env


@pytest.fixture
async def prod_like_db():
    base = make_url(os.environ["TEST_DATABASE_URL"])
    name = f"roles_{os.getpid()}_{random.randint(0, 10**9)}"
    admin = base.set(drivername="postgresql", database="postgres").render_as_string(hide_password=False)
    conn = await asyncpg.connect(admin)
    await conn.execute(f'CREATE DATABASE "{name}"')
    await conn.close()

    subprocess.run(["bash", str(ROOT / "scripts/db/10-roles.sh")], env=role_script_env(base, name),
                   check=True, capture_output=True)
    owner_url = base.set(database=name).render_as_string(hide_password=False)
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True,
                   env={**os.environ, "DATABASE_URL": owner_url}, capture_output=True, cwd=ROOT)
    yield base.set(database=name)
    conn = await asyncpg.connect(admin)
    await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    await conn.close()


def as_role(url, role, password):
    return url.set(username=role, password=password).render_as_string(hide_password=False)


async def test_bot_role_can_post_and_undo_but_cannot_rewrite_history(prod_like_db):
    engine, factory = make_session_factory(as_role(prod_like_db, "nisye_app", "app-secret"))
    try:
        settings = Settings(bot_token="1:x", database_url="x", owner_tg_ids="4242")
        async with factory() as s, s.begin():
            shop_id = await repos.ensure_shop(s, settings)
            user_id = await repos.user_id_for_tg(s, shop_id, 4242)
        async with factory() as s, s.begin():
            r = await service.save_entry(
                s, shop_id=shop_id, user_id=user_id, kind=DEBT, amount_qepik=500, note="",
                new_customer_name="Fərid", due_days=30, today=date(2026, 12, 3), tz=TZ,
                stale_days=60, intent_id="card-1")
        async with factory() as s, s.begin():
            await service.undo_entry(s, shop_id=shop_id, user_id=user_id, entry_id=r.entry.id)

        forbidden = [
            "UPDATE entries SET amount_qepik = 1",
            "DELETE FROM entries",
            "DELETE FROM customers",
            "UPDATE customers SET name = 'x'",
            "ALTER TABLE entries DISABLE TRIGGER entries_no_update_delete",
            "DROP TRIGGER entries_no_update_delete ON entries",
            "CREATE TABLE sneaky (id int)",
            "TRUNCATE entries",
        ]
        for sql in forbidden:
            with pytest.raises(DBAPIError) as exc:
                async with factory() as s, s.begin():
                    await s.execute(text(sql))
            assert "permission denied" in str(exc.value) or "must be owner" in str(exc.value), sql
    finally:
        await engine.dispose()


def test_backup_role_can_dump_but_not_write(prod_like_db, tmp_path):
    env = {**os.environ, "PGHOST": prod_like_db.host or "127.0.0.1",
           "PGPORT": str(prod_like_db.port or 5432), "PGUSER": "nisye_backup",
           "PGPASSWORD": "backup-secret", "PGDATABASE": prod_like_db.database,
           "BACKUP_DIR": str(tmp_path)}
    result = subprocess.run(["bash", str(ROOT / "scripts/backup.sh"), "once"], env=env,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    write = subprocess.run(["psql", "-Xq", "-c", "insert into shops(name) values ('x')"], env=env,
                           capture_output=True, text=True)
    assert write.returncode != 0 and "permission denied" in write.stderr


def test_role_script_is_idempotent(prod_like_db):
    base = prod_like_db
    env = role_script_env(base, base.database)
    again = subprocess.run(["bash", str(ROOT / "scripts/db/10-roles.sh")], env=env,
                           capture_output=True, text=True)
    assert again.returncode == 0, again.stderr

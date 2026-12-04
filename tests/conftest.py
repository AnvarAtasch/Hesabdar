"""Database tests run only when TEST_DATABASE_URL points at a disposable Postgres, e.g.

    TEST_DATABASE_URL=postgresql+asyncpg://nisye@127.0.0.1:5432/nisye_test pytest

The schema is rebuilt from the real Alembic migration at the start of the run, so the
tests also prove the migration works. NEVER point this at a database with real data."""
from __future__ import annotations

import os
import random
import subprocess
import sys

import pytest
import pytest_asyncio

from app.db.session import make_session_factory

TEST_DB = os.environ.get("TEST_DATABASE_URL")


def pytest_collection_modifyitems(config, items):
    if TEST_DB:
        return
    if os.environ.get("REQUIRE_DB"):  # set in CI so database tests can never silently skip
        raise pytest.UsageError("REQUIRE_DB is set but TEST_DATABASE_URL is not")
    skip = pytest.mark.skip(reason="TEST_DATABASE_URL not set")
    for item in items:
        if "db" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session", autouse=True)
def migrated_database():
    if not TEST_DB:
        yield
        return
    env = {**os.environ, "DATABASE_URL": TEST_DB}
    for target in (["downgrade", "base"], ["upgrade", "head"]):
        subprocess.run([sys.executable, "-m", "alembic", *target], check=True, env=env,
                       capture_output=True)
    yield


@pytest_asyncio.fixture
async def session_factory():
    engine, factory = make_session_factory(TEST_DB)
    yield factory
    await engine.dispose()


@pytest_asyncio.fixture
async def fresh_db_url():
    """A brand-new database migrated to head, dropped afterwards. For tests that need
    to see the whole database (bootstrap, roles) without other tests' rows."""
    import asyncpg
    from sqlalchemy.engine import make_url

    base = make_url(TEST_DB)
    name = f"fresh_{os.getpid()}_{random.randint(0, 10**9)}"
    admin_dsn = base.set(drivername="postgresql", database="postgres").render_as_string(hide_password=False)
    conn = await asyncpg.connect(admin_dsn)
    try:
        await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()
    url = base.set(database=name).render_as_string(hide_password=False)
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True,
                   env={**os.environ, "DATABASE_URL": url}, capture_output=True)
    yield url
    conn = await asyncpg.connect(admin_dsn)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        await conn.close()

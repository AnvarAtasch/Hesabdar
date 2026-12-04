"""The backup and restore scripts, run for real against the test Postgres.

A backup counts only if pg_dump succeeded and the archive reads back. A failed run must
never publish a file, report success, or prune older good backups."""
from __future__ import annotations

import calendar
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url

pytestmark = [
    pytest.mark.db,
    pytest.mark.skipif(shutil.which("pg_dump") is None, reason="pg_dump not installed"),
]

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def pg_env(database: str | None = None) -> dict[str, str]:
    url = make_url(os.environ["TEST_DATABASE_URL"])
    env = {**os.environ}
    env.update(
        PGHOST=url.host or "127.0.0.1",
        PGPORT=str(url.port or 5432),
        PGUSER=url.username or "postgres",
        PGDATABASE=database or url.database,
    )
    if url.password:
        env["PGPASSWORD"] = url.password
    return env


def run_backup(tmp_path: Path, database: str | None = None, **extra: str):
    env = {**pg_env(database), "BACKUP_DIR": str(tmp_path), **extra}
    return subprocess.run(["bash", str(SCRIPTS / "backup.sh"), "once"], env=env,
                          capture_output=True, text=True, timeout=120)


def dumps(path: Path) -> list[Path]:
    return sorted(path.glob("nisye-*.dump"))


def test_good_backup_is_published_private_and_readable(tmp_path):
    result = run_backup(tmp_path)
    assert result.returncode == 0, result.stderr
    (dump,) = dumps(tmp_path)
    assert dump.stat().st_mode & 0o077 == 0  # owner-only: it holds names and phones
    listing = subprocess.run(["pg_restore", "--list", str(dump)], capture_output=True, text=True)
    assert "TABLE DATA public entries" in listing.stdout
    assert (tmp_path / ".last_success").exists()
    assert "backup ok" in result.stdout


def test_failed_dump_publishes_nothing_and_keeps_old_backups(tmp_path):
    good = tmp_path / "nisye-2026-01-01T000000Z.dump"
    good.write_bytes(b"pretend good backup")
    old = time.time() - 90 * 86400
    os.utime(good, (old, old))  # older than KEEP_DAYS: a buggy script would prune it

    result = run_backup(tmp_path, database="no_such_database_for_backup_test", KEEP_MIN="0")

    assert result.returncode != 0
    assert "backup ok" not in result.stdout
    assert "FAILED" in result.stdout + result.stderr
    assert dumps(tmp_path) == [good]
    assert not (tmp_path / ".last_success").exists()
    assert not list(tmp_path.glob(".nisye-*"))  # no half-written temp file left behind


def test_prune_only_after_success_and_always_keeps_newest(tmp_path):
    now = time.time()
    for i in range(5):  # five ancient backups
        f = tmp_path / f"nisye-2025-01-0{i + 1}T000000Z.dump"
        f.write_bytes(b"x")
        os.utime(f, (now - (100 + i) * 86400,) * 2)
    result = run_backup(tmp_path, KEEP_DAYS="30", KEEP_MIN="3")
    assert result.returncode == 0, result.stderr
    remaining = dumps(tmp_path)
    # the new good dump plus the two newest old ones (KEEP_MIN=3 counts the new one)
    assert len(remaining) == 3
    assert tmp_path / "nisye-2025-01-01T000000Z.dump" in remaining


def test_unmigrated_database_is_skipped_not_failed(tmp_path):
    db = f"backup_empty_{os.getpid()}"
    env = pg_env("postgres")
    subprocess.run(["psql", "-Xq", "-c", f"create database {db}"], env=env, check=True)
    try:
        result = run_backup(tmp_path, database=db)
    finally:
        subprocess.run(["psql", "-Xq", "-c", f"drop database {db}"], env=env, check=True)
    assert result.returncode == 2
    assert dumps(tmp_path) == []
    assert "not migrated" in result.stdout


def run_restore_check(dump: Path, *flags: str):
    return subprocess.run(["bash", str(SCRIPTS / "restore_check.sh"), str(dump), *flags],
                          env=pg_env(), capture_output=True, text=True, timeout=120)


def test_restore_check_passes_for_a_fresh_dump(tmp_path):
    assert run_backup(tmp_path).returncode == 0
    (dump,) = dumps(tmp_path)
    result = run_restore_check(dump, "--exact")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "RESTORE OK" in result.stdout


def test_restore_check_fails_for_truncated_dump(tmp_path):
    assert run_backup(tmp_path).returncode == 0
    (dump,) = dumps(tmp_path)
    broken = tmp_path / "broken.dump"
    broken.write_bytes(dump.read_bytes()[: dump.stat().st_size // 2])
    result = run_restore_check(broken)
    assert result.returncode != 0
    assert "RESTORE OK" not in result.stdout


def test_restore_check_fails_for_empty_file(tmp_path):
    empty = tmp_path / "empty.dump"
    empty.write_bytes(b"")
    result = run_restore_check(empty)
    assert result.returncode != 0
    assert "RESTORE OK" not in result.stdout


def test_restore_check_exact_detects_writes_after_the_dump(tmp_path):
    assert run_backup(tmp_path).returncode == 0
    (dump,) = dumps(tmp_path)
    subprocess.run(["psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-c",
                    "insert into shops(name) values ('written after the dump')"],
                   env=pg_env(), check=True)
    result = run_restore_check(dump, "--exact")
    assert result.returncode != 0
    assert "differs from the live database" in result.stdout


# ---- V2 verification findings -----------------------------------------------------

def shim(tmp_path: Path, name: str, body: str) -> dict[str, str]:
    """Put a fake `name` command first on PATH (the real one stays reachable by full path)."""
    bindir = tmp_path / "shimbin"
    bindir.mkdir(exist_ok=True)
    tool = bindir / name
    tool.write_text("#!/usr/bin/env bash\n" + body)
    tool.chmod(0o755)
    return {"PATH": f"{bindir}:{os.environ['PATH']}"}


def run_loop_once(tmp_path: Path, **extra: str):
    """The production code path: `backup.sh loop`, stopped after one iteration."""
    env = {**pg_env(), "BACKUP_DIR": str(tmp_path / "out"), "LOOP_ITERATIONS": "1",
           "RETRY_SECONDS": "0", **extra}
    return subprocess.run(["bash", str(SCRIPTS / "backup.sh")], env=env,
                          capture_output=True, text=True, timeout=120)


def check(tmp_path: Path):
    env = {**os.environ, "BACKUP_DIR": str(tmp_path / "out")}
    return subprocess.run(["bash", str(SCRIPTS / "backup.sh"), "check"], env=env,
                          capture_output=True, text=True)


@pytest.mark.parametrize("mode", ["loop", "once"])
def test_V2_R1_failed_publish_is_a_failure_in_every_mode(tmp_path, mode):
    env = shim(tmp_path, "mv", "exit 1\n")  # the final move into place fails
    if mode == "loop":
        result = run_loop_once(tmp_path, **env)
    else:
        result = run_backup(tmp_path / "out", **env)
    out = tmp_path / "out"
    assert "backup ok" not in result.stdout
    assert "FAILED" in result.stdout + result.stderr
    assert dumps(out) == []
    assert not (out / ".last_success").exists()
    assert check(tmp_path).returncode != 0  # the healthcheck must report it


def test_V2_R1_good_loop_iteration_is_healthy(tmp_path):
    result = run_loop_once(tmp_path)
    assert "backup ok" in result.stdout, result.stdout + result.stderr
    assert len(dumps(tmp_path / "out")) == 1
    assert check(tmp_path).returncode == 0


def test_V2_R1_archive_with_truncated_payload_is_not_published(tmp_path):
    real = shutil.which("pg_dump")
    env = shim(tmp_path, "pg_dump", f'''
"{real}" "$@" || exit $?
for a in "$@"; do case "$a" in --file=*) f="${{a#--file=}}";; esac; done
truncate -s -16 "$f"
''')
    result = run_loop_once(tmp_path, **env)
    assert "backup ok" not in result.stdout
    assert dumps(tmp_path / "out") == []
    assert not (tmp_path / "out" / ".last_success").exists()


def test_V2_R2_exact_check_catches_a_changed_customer(tmp_path):
    assert run_backup(tmp_path).returncode == 0
    (dump,) = dumps(tmp_path)
    env = pg_env()
    rows = subprocess.run(
        ["psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-c",
         "insert into shops(name) values ('R2') returning id"], env=env, capture_output=True,
        text=True, check=True)
    # a customer row that existed at dump time is needed: make one, dump again, then change it
    shop_id = rows.stdout.strip().splitlines()[0]
    subprocess.run(["psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-c",
                    f"insert into customers(shop_id, name, phone) values ({shop_id}, 'Old Name', '+994')"],
                   env=env, check=True)
    for f in dumps(tmp_path):
        f.unlink()
    assert run_backup(tmp_path).returncode == 0
    (dump,) = dumps(tmp_path)
    assert run_restore_check(dump, "--exact").returncode == 0  # unchanged: passes
    subprocess.run(["psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-c",
                    "update customers set name = 'New Name' where name = 'Old Name'"],
                   env=env, check=True)
    result = run_restore_check(dump, "--exact")
    assert result.returncode != 0
    assert "differs from the live database" in result.stdout


def test_V2_R2_exact_check_catches_a_moved_sequence(tmp_path):
    assert run_backup(tmp_path).returncode == 0
    (dump,) = dumps(tmp_path)
    # same rows afterwards, but the id sequence has moved on: new ids would differ after a move
    subprocess.run(["psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-c",
                    "insert into shops(name) values ('gone'); delete from shops where name = 'gone'"],
                   env=pg_env(), check=True)
    result = run_restore_check(dump, "--exact")
    assert result.returncode != 0
    assert "differs from the live database" in result.stdout


# ---- V3 verification findings -----------------------------------------------------

import contextlib  # noqa: E402
import random  # noqa: E402
import sys  # noqa: E402


@contextlib.contextmanager
def throwaway_db():
    """A separate migrated database, for tests that change the schema itself."""
    name = f"v3_{os.getpid()}_{random.randint(0, 10**9)}"
    admin = pg_env("postgres")
    subprocess.run(["psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-c", f'create database "{name}"'],
                   env=admin, check=True)
    try:
        url = make_url(os.environ["TEST_DATABASE_URL"]).set(database=name)
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True,
                       capture_output=True,
                       env={**os.environ, "DATABASE_URL": url.render_as_string(hide_password=False)})
        yield name
    finally:
        subprocess.run(["psql", "-Xq", "-c", f'drop database if exists "{name}" with (force)'],
                       env=admin, check=True)


def psql(database: str, sql: str) -> str:
    return subprocess.run(["psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-c", sql],
                          env=pg_env(database), capture_output=True, text=True, check=True).stdout


def restore_check_on(database: str, dump: Path, *flags: str):
    return subprocess.run(["bash", str(SCRIPTS / "restore_check.sh"), str(dump), *flags],
                          env=pg_env(database), capture_output=True, text=True, timeout=120)


def two_backups(tmp_path: Path) -> tuple[Path, Path]:
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    (older,) = dumps(out)
    time.sleep(1.1)  # the next dump gets its own timestamped name
    assert run_backup(out).returncode == 0
    (newer,) = [d for d in dumps(out) if d != older]
    return older, newer


def test_V3_R1_check_fails_when_the_published_dump_is_gone(tmp_path):
    older, newer = two_backups(tmp_path)
    assert check(tmp_path).returncode == 0
    moved = tmp_path / newer.name
    newer.rename(moved)  # only the older copy is left in the folder
    result = check(tmp_path)
    assert result.returncode != 0, result.stdout
    assert newer.name in result.stdout
    moved.rename(newer)
    assert check(tmp_path).returncode == 0


def test_V3_R1_check_fails_when_the_published_dump_was_changed(tmp_path):
    _, newer = two_backups(tmp_path)
    with open(newer, "r+b") as f:
        f.truncate(newer.stat().st_size - 16)
    result = check(tmp_path)
    assert result.returncode != 0, result.stdout


def test_V3_R1_marker_without_a_file_name_is_not_trusted(tmp_path):
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    (out / ".last_success").write_text(f"{int(time.time())}\n")  # the M1.2 format
    assert check(tmp_path).returncode != 0


def test_V3_R1_check_reports_the_dump_it_vouches_for(tmp_path):
    _, newer = two_backups(tmp_path)
    result = check(tmp_path)
    assert result.returncode == 0
    assert newer.name in result.stdout


def test_V3_R2_exact_check_catches_a_changed_column_default(tmp_path):
    with throwaway_db() as db:
        assert run_backup(tmp_path, database=db).returncode == 0
        (dump,) = dumps(tmp_path)
        assert restore_check_on(db, dump, "--exact").returncode == 0
        psql(db, "alter table entries alter column created_at set default now()")
        result = restore_check_on(db, dump, "--exact")
        assert result.returncode != 0, result.stdout
        assert "differs from the live database" in result.stdout


def test_V3_R2_exact_check_catches_a_changed_column_type(tmp_path):
    with throwaway_db() as db:
        assert run_backup(tmp_path, database=db).returncode == 0
        (dump,) = dumps(tmp_path)
        psql(db, "alter table customers alter column phone type varchar(200)")
        result = restore_check_on(db, dump, "--exact")
        assert result.returncode != 0, result.stdout


def test_V3_R2_exact_check_catches_a_disabled_guard_on_the_live_side(tmp_path):
    with throwaway_db() as db:
        assert run_backup(tmp_path, database=db).returncode == 0
        (dump,) = dumps(tmp_path)
        psql(db, "alter table entries disable trigger entries_no_update_delete")
        result = restore_check_on(db, dump, "--exact")
        assert result.returncode != 0, result.stdout
        assert "differs from the live database" in result.stdout


def test_V3_R2_restored_copy_with_a_disabled_guard_fails(tmp_path):
    with throwaway_db() as db:
        psql(db, "alter table entries disable trigger entries_no_update_delete")
        assert run_backup(tmp_path, database=db).returncode == 0
        (dump,) = dumps(tmp_path)
        result = restore_check_on(db, dump)  # even without --exact
        assert result.returncode != 0, result.stdout
        assert "entries_no_update_delete" in result.stdout


# Off-server copy: its age is what bounds the loss when the server itself is lost.

import sys  # noqa: E402

# Fake `aws` (s3 and s3api, both IAM profiles, conditional writes, injected failures):
# see tests/fake_aws.py.
FAKE_AWS = f'exec "{sys.executable}" -I "{Path(__file__).with_name("fake_aws.py")}" "$@"\n'


def offsite_sync(tmp_path: Path, **extra: str):
    env = {**os.environ, **shim(tmp_path, "aws", FAKE_AWS), "FAKE_S3": str(tmp_path / "s3"), **extra}
    return subprocess.run(["bash", str(SCRIPTS / "offsite_sync.sh"), str(tmp_path / "out"),
                           "s3://bucket/nisye"], env=env, capture_output=True, text=True, timeout=60)


def check_offsite(tmp_path: Path, hours: str = "27"):
    env = {**os.environ, "BACKUP_DIR": str(tmp_path / "out"), "OFFSITE_MAX_AGE_HOURS": hours}
    return subprocess.run(["bash", str(SCRIPTS / "backup.sh"), "check"], env=env,
                          capture_output=True, text=True)


def test_V3_offsite_copy_is_verified_and_counted(tmp_path):
    assert run_backup(tmp_path / "out").returncode == 0
    (dump,) = dumps(tmp_path / "out")
    result = offsite_sync(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "s3" / "bucket" / "nisye" / dump.name).exists()
    ok = check_offsite(tmp_path)
    assert ok.returncode == 0, ok.stdout
    assert "off-server" in ok.stdout


def test_V3_missing_offsite_copy_is_unhealthy_when_monitored(tmp_path):
    assert run_backup(tmp_path / "out").returncode == 0
    assert check(tmp_path).returncode == 0           # not monitored: local check only
    assert check_offsite(tmp_path).returncode != 0   # monitored: no off-server copy yet


def test_V3_old_offsite_copy_is_unhealthy(tmp_path):
    """The sync ran before the newest dump, so the newest copy off the server holds day-old data."""
    assert run_backup(tmp_path / "out").returncode == 0
    assert offsite_sync(tmp_path).returncode == 0
    marker = tmp_path / "out" / ".offsite_success"
    epoch, *rest = marker.read_text().split()
    marker.write_text(" ".join([str(int(epoch) - 30 * 3600), *rest]) + "\n")
    result = check_offsite(tmp_path)
    assert result.returncode != 0, result.stdout


def test_V3_failed_offsite_sync_records_nothing(tmp_path):
    assert run_backup(tmp_path / "out").returncode == 0
    result = offsite_sync(tmp_path, FAKE_S3_FAIL="1")
    assert result.returncode != 0
    assert not (tmp_path / "out" / ".offsite_success").exists()


def test_V3_offsite_copy_that_arrives_damaged_records_nothing(tmp_path):
    assert run_backup(tmp_path / "out").returncode == 0
    result = offsite_sync(tmp_path, FAKE_S3_CORRUPT_PUT="1")
    assert result.returncode != 0
    assert not (tmp_path / "out" / ".offsite_success").exists()


# ---- V4 verification findings -----------------------------------------------------

import hashlib  # noqa: E402

REAL_MV = shutil.which("mv")
REAL_DATE = shutil.which("date")


def race_env(tmp_path: Path, gate: Path, **extra: str) -> dict[str, str]:
    """`date` gives every run the same second (same file name); `mv` of a .dump waits at
    `gate` until the test removes it, i.e. right before the dump is published."""
    env = {**pg_env(), "BACKUP_DIR": str(tmp_path / "out"), "GATE": str(gate), **extra}
    env.update(shim(tmp_path, "date", f'''
for a in "$@"; do case "$a" in *%H%M%S*) echo 2026-12-03T120000Z; exit 0;; esac; done
exec "{REAL_DATE}" "$@"
'''))
    shim(tmp_path, "mv", f'''
for last in "$@"; do :; done
case "$last" in *.dump)
  touch "$GATE.arrived"
  i=0; while [ -e "$GATE" ] && [ $i -lt 600 ]; do sleep 0.1; i=$((i + 1)); done ;;
esac
exec "{REAL_MV}" "$@"
''')
    return env


def start_backup(env):
    return subprocess.Popen(["bash", str(SCRIPTS / "backup.sh"), "once"], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def wait_for(path: Path, seconds: float) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if path.exists():
            return True
        time.sleep(0.05)
    return False


def dump_has_shop(dump: Path, name: str) -> bool:
    data = subprocess.run(["pg_restore", "--data-only", "--table=shops", "--file=-", str(dump)],
                          capture_output=True, text=True, check=True).stdout
    return name in data


def marker_fields(path: Path) -> list[str]:
    return path.read_text().split()


NEEDS_FLOCK = pytest.mark.skipif(shutil.which("flock") is None, reason="flock is not installed")
LOCKS = [pytest.param("flock", marks=NEEDS_FLOCK), "mkdir"]


@pytest.mark.parametrize("lock", LOCKS)
def test_V4_1_overlapping_backups_keep_the_newer_snapshot(tmp_path, lock):
    out = tmp_path / "out"
    gate_a, gate_b = tmp_path / "gate-a", tmp_path / "gate-b"
    gate_a.touch()
    gate_b.touch()
    extra = {"BACKUP_LOCK": lock}
    a = start_backup(race_env(tmp_path, gate_a, **extra))  # e.g. the daily loop
    try:
        assert wait_for(Path(f"{gate_a}.arrived"), 60), "first backup never got to publishing"
        later = f"V4-race-{random.randint(0, 10**9)}"
        psql(make_url(os.environ["TEST_DATABASE_URL"]).database,
             f"insert into shops(name) values ('{later}')")  # committed after A's snapshot
        b = start_backup(race_env(tmp_path, gate_b, **extra))  # e.g. a manual `once`
        if wait_for(Path(f"{gate_b}.arrived"), 5):
            gate_b.unlink()  # B (newer) publishes first ...
            b.wait(60)
        else:
            gate_b.unlink()
        gate_a.unlink()  # ... then A (older) publishes
        a_out, _ = a.communicate(timeout=120)
        b_out, _ = b.communicate(timeout=120)
    finally:
        for g in (gate_a, gate_b):
            g.unlink(missing_ok=True)
        a.kill() if a.poll() is None else None
    assert a.returncode == 0, a_out
    assert b.returncode == 0, b_out
    published = dumps(out)
    assert len(published) == 2, (published, a_out, b_out)  # nothing was overwritten
    newest = out / marker_fields(out / ".last_success")[1]
    assert dump_has_shop(newest, later), "the marker must name the newer snapshot"
    assert check(tmp_path).returncode == 0


def test_V4_1_backup_that_cannot_get_the_lock_in_time_fails_cleanly(tmp_path):
    out = tmp_path / "out"
    gate = tmp_path / "gate-a"
    gate.touch()
    a = start_backup(race_env(tmp_path, gate))
    try:
        assert wait_for(Path(f"{gate}.arrived"), 60)
        b = subprocess.run(["bash", str(SCRIPTS / "backup.sh"), "once"], capture_output=True,
                           text=True, timeout=60,
                           env={**pg_env(), "BACKUP_DIR": str(out), "LOCK_WAIT_SECONDS": "1"})
        assert b.returncode != 0
        assert "another backup" in b.stdout
        assert dumps(out) == []  # B published nothing while A was still running
    finally:
        gate.unlink(missing_ok=True)
        a.communicate(timeout=120)
    assert a.returncode == 0
    assert len(dumps(out)) == 1


def corrupt_same_size(path: Path) -> None:
    size = path.stat().st_size
    with open(path, "r+b") as f:
        f.write(b"XXXXXX")  # first six bytes, length unchanged
    assert path.stat().st_size == size


def test_V4_2_marker_carries_the_checksum_of_the_verified_dump(tmp_path):
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    epoch, name, size, digest = marker_fields(out / ".last_success")
    assert digest == hashlib.sha256((out / name).read_bytes()).hexdigest()


def test_V4_2_same_size_corruption_fails_the_healthcheck(tmp_path):
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    assert check(tmp_path).returncode == 0
    (dump,) = dumps(out)
    corrupt_same_size(dump)
    result = check(tmp_path)
    assert result.returncode != 0, result.stdout
    assert dump.name in result.stdout


def test_V4_2_same_size_corruption_is_not_confirmed_off_server(tmp_path):
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    (dump,) = dumps(out)
    corrupt_same_size(dump)
    result = offsite_sync(tmp_path)
    assert result.returncode != 0, result.stdout
    assert not (out / ".offsite_success").exists()
    assert check_offsite(tmp_path).returncode != 0


# Monthly proof of the off-server copy: download with a separate read-only profile.

FAKE_AWS_READ = FAKE_AWS  # downloads are part of the one fake now


def offsite_fetch(tmp_path: Path, **extra: str):
    env = {**os.environ, **shim(tmp_path, "aws", FAKE_AWS_READ), "FAKE_S3": str(tmp_path / "s3"),
           **extra}
    return subprocess.run(["bash", str(SCRIPTS / "offsite_fetch.sh"), str(tmp_path / "out"),
                           "s3://bucket/nisye"], env=env, capture_output=True, text=True, timeout=60)


def synced(tmp_path: Path) -> Path:
    assert run_backup(tmp_path / "out").returncode == 0
    assert offsite_sync(tmp_path).returncode == 0
    (dump,) = dumps(tmp_path / "out")
    return dump


def test_V4_3_fetch_uses_the_restore_profile_and_a_fresh_private_file(tmp_path):
    dump = synced(tmp_path)
    (tmp_path / "s3.profiles").unlink(missing_ok=True)  # the upload reads back too
    first = offsite_fetch(tmp_path)
    second = offsite_fetch(tmp_path)
    assert first.returncode == 0, first.stdout + first.stderr
    assert second.returncode == 0
    got = [Path(r.stdout.strip()) for r in (first, second)]
    assert got[0] != got[1]  # a new temp file every time
    for f in got:
        assert f.parent == tmp_path / "out" and f.name.startswith(".")  # never synced back
        assert f.stat().st_mode & 0o077 == 0
        assert f.read_bytes() == dump.read_bytes()
    profiles = (tmp_path / "s3.profiles").read_text().split()
    assert profiles and set(profiles) == {"nisye-restore"}


def test_V4_3_failed_download_leaves_nothing_and_prints_no_path(tmp_path):
    synced(tmp_path)
    result = offsite_fetch(tmp_path, FAKE_S3_GET_FAIL="1")
    assert result.returncode != 0
    assert result.stdout.strip() == ""
    assert not list((tmp_path / "out").glob(".offsite-check*"))


def test_V4_3_downloaded_copy_with_other_bytes_is_rejected(tmp_path):
    dump = synced(tmp_path)
    corrupt_same_size(tmp_path / "s3" / "bucket" / "nisye" / dump.name)
    result = offsite_fetch(tmp_path)
    assert result.returncode != 0
    assert result.stdout.strip() == ""
    assert not list((tmp_path / "out").glob(".offsite-check*"))


def test_V4_4_exact_check_catches_a_different_unused_next_id(tmp_path):
    with throwaway_db() as db:
        psql(db, "select setval('customers_id_seq', 10001, false)")
        assert run_backup(tmp_path, database=db).returncode == 0
        (dump,) = dumps(tmp_path)
        assert restore_check_on(db, dump, "--exact").returncode == 0
        psql(db, "select setval('customers_id_seq', 20001, false)")
        result = restore_check_on(db, dump, "--exact")
        assert result.returncode != 0, result.stdout
        assert "differs from the live database" in result.stdout


# ---- V5 verification findings -----------------------------------------------------

BUCKET = Path("bucket") / "nisye"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def remote(tmp_path: Path, name: str) -> Path:
    return tmp_path / "s3" / BUCKET / name


def two_synced(tmp_path: Path) -> tuple[Path, Path]:
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    assert offsite_sync(tmp_path).returncode == 0
    (first,) = dumps(out)
    time.sleep(1.1)
    assert run_backup(out).returncode == 0
    assert offsite_sync(tmp_path).returncode == 0
    (second,) = [d for d in dumps(out) if d != first]
    return first, second


def fetch_on_new_server(tmp_path: Path, *args: str, **extra: str):
    """The old server is gone: an empty folder, only the bucket and the restore profile."""
    new = tmp_path / "new-server" / "backups"
    env = {**os.environ, **shim(tmp_path, "aws", FAKE_AWS), "FAKE_S3": str(tmp_path / "s3"), **extra}
    result = subprocess.run(["bash", str(SCRIPTS / "offsite_fetch.sh"), str(new), "s3://bucket/nisye",
                             *args], env=env, capture_output=True, text=True, timeout=60)
    return result, new


def test_V5_1_bucket_holds_the_pointer_and_a_checksum_per_dump(tmp_path):
    first, second = two_synced(tmp_path)
    latest = remote(tmp_path, "LATEST").read_text().split()
    assert latest[1:4] == [second.name, str(second.stat().st_size), sha(second)]
    for d in (first, second):
        assert remote(tmp_path, d.name + ".sha256").read_text().split()[1:4] == \
            [d.name, str(d.stat().st_size), sha(d)]


def test_V5_1_fetch_on_an_empty_disk_gets_the_newest_verified_dump(tmp_path):
    _, second = two_synced(tmp_path)
    result, new = fetch_on_new_server(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    got = Path(result.stdout.strip())
    assert got.parent == new and got.read_bytes() == second.read_bytes()
    assert got.stat().st_mode & 0o077 == 0
    # the restore profile only ever downloads: no listing permission is needed
    calls = (tmp_path / "s3.calls").read_text().splitlines()
    assert {c for c in calls if c.startswith("nisye-restore")} == {"nisye-restore s3 cp"}


def test_V5_1_fetch_a_named_older_dump_on_an_empty_disk(tmp_path):
    first, _ = two_synced(tmp_path)
    result, _ = fetch_on_new_server(tmp_path, first.name)
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()).read_bytes() == first.read_bytes()


def test_V5_1_fetch_on_an_empty_disk_rejects_other_bytes(tmp_path):
    _, second = two_synced(tmp_path)
    corrupt_same_size(remote(tmp_path, second.name))
    result, new = fetch_on_new_server(tmp_path)
    assert result.returncode != 0
    assert result.stdout.strip() == ""
    assert not list(new.glob(".offsite-check*"))


@pytest.mark.parametrize("name", ["../evil.dump", "LATEST", "nisye-x.dump/../../y"])
def test_V5_1_fetch_refuses_odd_names(tmp_path, name):
    two_synced(tmp_path)
    result, _ = fetch_on_new_server(tmp_path, name)
    assert result.returncode != 0
    assert result.stdout.strip() == ""


def test_V5_2_upload_never_replaces_a_dump_already_in_the_bucket(tmp_path):
    first, _ = two_synced(tmp_path)
    original = remote(tmp_path, first.name).read_bytes()
    corrupt_same_size(first)  # an older local dump goes bad ...
    later = time.time() + 3600
    os.utime(first, (later, later))  # ... and looks newer than the uploaded one
    result = offsite_sync(tmp_path)
    assert result.returncode == 0, result.stdout  # the newest dump is fine
    assert remote(tmp_path, first.name).read_bytes() == original
    fetched, _ = fetch_on_new_server(tmp_path, first.name)
    assert fetched.returncode == 0, fetched.stderr  # the old restore point is still usable


def test_V5_2_different_file_under_the_same_name_is_not_overwritten(tmp_path):
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    assert offsite_sync(tmp_path).returncode == 0
    (dump,) = dumps(out)
    obj = remote(tmp_path, dump.name)
    with open(obj, "r+b") as f:
        f.truncate(100)
    result = offsite_sync(tmp_path)
    assert result.returncode != 0, result.stdout
    assert obj.stat().st_size == 100  # left for a human to look at, never replaced


def start_offsite_sync(tmp_path: Path, gate: Path, lock: str):
    env = {**os.environ, **shim(tmp_path, "aws", FAKE_AWS), "FAKE_S3": str(tmp_path / "s3"),
           "FAKE_GATE": str(gate), "BACKUP_LOCK": lock}
    return subprocess.Popen(["bash", str(SCRIPTS / "offsite_sync.sh"), str(tmp_path / "out"),
                             "s3://bucket/nisye"], env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)


@pytest.mark.parametrize("lock", LOCKS)
def test_V5_3_overlapping_uploads_never_move_the_pointer_back(tmp_path, lock):
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    (first,) = dumps(out)
    gate_1, gate_2 = tmp_path / "gate-1", tmp_path / "gate-2"
    gate_1.touch()
    gate_2.touch()
    p1 = start_offsite_sync(tmp_path, gate_1, lock)  # e.g. cron, for the first dump
    try:
        assert wait_for(Path(f"{gate_1}.arrived"), 30)
        time.sleep(1.1)
        assert run_backup(out).returncode == 0  # a newer dump appears meanwhile
        (second,) = [d for d in dumps(out) if d != first]
        p2 = start_offsite_sync(tmp_path, gate_2, lock)  # e.g. a manual run
        if wait_for(Path(f"{gate_2}.arrived"), 5):
            gate_2.unlink()  # the newer upload finishes first ...
            p2.wait(60)
        else:
            gate_2.unlink()
        gate_1.unlink()  # ... then the older one
        out1, _ = p1.communicate(timeout=120)
        out2, _ = p2.communicate(timeout=120)
    finally:
        for g in (gate_1, gate_2):
            g.unlink(missing_ok=True)
        p1.kill() if p1.poll() is None else None
    assert p1.returncode == 0, out1
    assert p2.returncode == 0, out2
    assert marker_fields(out / ".offsite_success")[1] == second.name
    assert remote(tmp_path, "LATEST").read_text().split()[1] == second.name
    fetched, _ = fetch_on_new_server(tmp_path)
    assert Path(fetched.stdout.strip()).read_bytes() == second.read_bytes()


def dead_pid() -> int:
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def test_V5_4_empty_lock_folder_left_by_a_crash_does_not_block(tmp_path):
    out = tmp_path / "out"
    (out / ".backup.lock.d").mkdir(parents=True)  # what an M1.4 crash could leave
    result = run_backup(out, BACKUP_LOCK="mkdir", LOCK_WAIT_SECONDS="2")
    assert result.returncode == 0, result.stdout


def test_V5_4_lock_of_a_dead_process_is_taken_over(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    os.symlink(str(dead_pid()), out / ".backup.lock.pid")
    result = run_backup(out, BACKUP_LOCK="mkdir", LOCK_WAIT_SECONDS="2")
    assert result.returncode == 0, result.stdout
    assert not (out / ".backup.lock.pid").is_symlink()  # released afterwards


def test_V5_4_lock_of_a_live_process_is_respected_and_says_how_to_recover(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    holder = subprocess.Popen(["sleep", "30"])
    try:
        os.symlink(str(holder.pid), out / ".backup.lock.pid")
        result = run_backup(out, BACKUP_LOCK="mkdir", LOCK_WAIT_SECONDS="1")
        assert result.returncode != 0
        assert "another backup" in result.stdout
        assert ".backup.lock.pid" in result.stdout  # what to remove if nothing is running
        assert dumps(out) == []
        assert os.readlink(out / ".backup.lock.pid") == str(holder.pid)  # not stolen
    finally:
        holder.kill()
        holder.wait()



# ---- V6 verification findings -----------------------------------------------------
# Every test here talks to the bucket only through tests/fake_aws.py, which behaves like S3
# for the calls the scripts make (see its docstring). "Another folder" stands for another
# server, or an old copy of the backups folder, uploading to the same bucket.

REAL_PG_DUMP = shutil.which("pg_dump")


def sync_from(tmp_path: Path, folder: Path, fail_at: int | None = None, **extra: str):
    """One offsite_sync.sh run; with fail_at, S3 call number `fail_at` of this run fails (503)."""
    (tmp_path / "s3.count").unlink(missing_ok=True)
    env = {**os.environ, **shim(tmp_path, "aws", FAKE_AWS), "FAKE_S3": str(tmp_path / "s3"), **extra}
    if fail_at is not None:
        env["FAKE_FAIL_AT"] = str(fail_at)
    return subprocess.run(["bash", str(SCRIPTS / "offsite_sync.sh"), str(folder), "s3://bucket/nisye"],
                          env=env, capture_output=True, text=True, timeout=60)


def start_sync_from(tmp_path: Path, folder: Path, gate: Path, gate_on: str):
    env = {**os.environ, **shim(tmp_path, "aws", FAKE_AWS), "FAKE_S3": str(tmp_path / "s3"),
           "FAKE_GATE": str(gate), "FAKE_GATE_ON": gate_on}
    return subprocess.Popen(["bash", str(SCRIPTS / "offsite_sync.sh"), str(folder), "s3://bucket/nisye"],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def other_folder(tmp_path: Path, name: str, data: bytes, epoch: str) -> Path:
    """A backups folder that holds `data` as dump `name`, with a marker vouching for it,
    and no record of any earlier upload."""
    folder = tmp_path / f"server-{random.randint(0, 10**9)}"
    folder.mkdir(mode=0o700)
    dump = folder / name
    dump.write_bytes(data)
    dump.chmod(0o600)
    (folder / ".last_success").write_text(
        f"{epoch} {name} {len(data)} {hashlib.sha256(data).hexdigest()}\n")
    return folder


def bucket_state(tmp_path: Path) -> dict[str, bytes]:
    base = tmp_path / "s3" / BUCKET
    if not base.exists():
        return {}
    return {p.name: p.read_bytes() for p in sorted(base.iterdir())
            if p.is_file() and not p.name.startswith(".")}


def record(tmp_path: Path, key: str) -> list[str]:
    return remote(tmp_path, key).read_text().split()


def assert_bucket_consistent(tmp_path: Path) -> None:
    """Every record in the bucket describes the bytes it names; so does LATEST."""
    state = bucket_state(tmp_path)
    for key, text in state.items():
        if key == "LATEST" or key.endswith(".sha256"):
            epoch, name, size, digest = text.decode().split()[:4]
            assert name in state, f"{key} names {name}, which is not in the bucket"
            assert hashlib.sha256(state[name]).hexdigest() == digest, f"{key} does not match {name}"
            assert len(state[name]) == int(size)


def different_same_size(data: bytes) -> bytes:
    changed = bytearray(data)
    changed[len(changed) // 2] ^= 0xFF
    return bytes(changed)


@pytest.mark.parametrize("fail_at", [1, 2, 3, None])
def test_V6_1_failed_or_refused_upload_never_replaces_a_published_dump(tmp_path, fail_at):
    # High: a 503 on the first S3 call used to read as "not in the bucket", and the run then
    # wrote another file over the published dump.
    first, _ = two_synced(tmp_path)
    before = bucket_state(tmp_path)
    other = other_folder(tmp_path, first.name, first.read_bytes() + b"other bytes",
                         record(tmp_path, first.name + ".sha256")[0])
    result = sync_from(tmp_path, other, fail_at=fail_at)
    assert result.returncode != 0, result.stdout
    assert bucket_state(tmp_path) == before


def test_V6_1_two_servers_publishing_one_name_the_first_wins_the_other_fails(tmp_path):
    # High: the check for a free name and the upload must be one step, also between two
    # independent senders that both find the name free.
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    (dump,) = dumps(out)
    epoch = marker_fields(out / ".last_success")[0]
    other = other_folder(tmp_path, dump.name, dump.read_bytes() + b"other bytes", epoch)
    gate_a, gate_b = tmp_path / "gate-a", tmp_path / "gate-b"
    gate_a.touch()
    gate_b.touch()
    a = start_sync_from(tmp_path, out, gate_a, "nisye-*.dump")
    b = start_sync_from(tmp_path, other, gate_b, "nisye-*.dump")
    try:
        assert wait_for(Path(f"{gate_a}.arrived"), 30) and wait_for(Path(f"{gate_b}.arrived"), 30)
        gate_a.unlink()  # both found the name free; A uploads first ...
        a_out, _ = a.communicate(timeout=60)
        gate_b.unlink()  # ... then B, with other bytes under the same name
        b_out, _ = b.communicate(timeout=60)
    finally:
        for g in (gate_a, gate_b):
            g.unlink(missing_ok=True)
        for p in (a, b):
            p.kill() if p.poll() is None else None
    assert a.returncode == 0, a_out
    assert b.returncode != 0, b_out
    assert remote(tmp_path, dump.name).read_bytes() == dump.read_bytes()
    assert record(tmp_path, dump.name + ".sha256")[3] == sha(dump)
    assert record(tmp_path, "LATEST")[3] == sha(dump)
    fetched, _ = fetch_on_new_server(tmp_path)
    assert fetched.returncode == 0, fetched.stderr


@pytest.mark.parametrize("fail_at", range(1, 8))
def test_V6_1_a_failure_at_any_step_leaves_a_usable_bucket(tmp_path, fail_at):
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    assert offsite_sync(tmp_path).returncode == 0
    (first,) = dumps(out)
    time.sleep(1.1)
    assert run_backup(out).returncode == 0
    (second,) = [d for d in dumps(out) if d != first]
    latest_epoch = int(record(tmp_path, "LATEST")[0])
    result = sync_from(tmp_path, out, fail_at=fail_at)
    assert_bucket_consistent(tmp_path)
    assert int(record(tmp_path, "LATEST")[0]) >= latest_epoch
    if result.returncode != 0:
        assert marker_fields(out / ".offsite_success")[1] == first.name  # nothing claimed
    again = sync_from(tmp_path, out)
    assert again.returncode == 0, again.stdout
    assert record(tmp_path, "LATEST")[1] == second.name
    fetched, _ = fetch_on_new_server(tmp_path)
    assert Path(fetched.stdout.strip()).read_bytes() == second.read_bytes()


def test_V6_2_same_size_other_bytes_is_an_error_and_records_stay(tmp_path):
    # Medium: same name and size, other bytes. The run used to say "offsite ok" and rewrite
    # <name>.sha256 and LATEST with its own checksum, so no download passed any more.
    _, second = two_synced(tmp_path)
    before = bucket_state(tmp_path)
    other = other_folder(tmp_path, second.name, different_same_size(second.read_bytes()),
                         record(tmp_path, second.name + ".sha256")[0])
    result = sync_from(tmp_path, other)
    assert result.returncode != 0, result.stdout
    assert bucket_state(tmp_path) == before
    for args in ((), (second.name,)):
        fetched, _ = fetch_on_new_server(tmp_path, *args)
        assert fetched.returncode == 0, fetched.stderr
        assert Path(fetched.stdout.strip()).read_bytes() == second.read_bytes()


def test_V6_2_publishing_an_identical_copy_again_is_fine_and_changes_nothing(tmp_path):
    _, second = two_synced(tmp_path)
    before = bucket_state(tmp_path)
    other = other_folder(tmp_path, second.name, second.read_bytes(),
                         record(tmp_path, second.name + ".sha256")[0])
    result = sync_from(tmp_path, other)
    assert result.returncode == 0, result.stdout
    assert bucket_state(tmp_path) == before


def test_V6_3_an_old_folder_without_upload_record_never_moves_latest_back(tmp_path):
    # Medium: an old copy of the folder (old dump and .last_success, no .offsite_success)
    # used to point LATEST back at the old dump.
    first, second = two_synced(tmp_path)
    latest = remote(tmp_path, "LATEST").read_bytes()
    old = other_folder(tmp_path, first.name, first.read_bytes(),
                       record(tmp_path, first.name + ".sha256")[0])
    result = sync_from(tmp_path, old)
    assert result.returncode == 0, result.stdout
    assert remote(tmp_path, "LATEST").read_bytes() == latest
    fetched, _ = fetch_on_new_server(tmp_path)
    assert Path(fetched.stdout.strip()).read_bytes() == second.read_bytes()


def test_V6_3_two_servers_updating_latest_keep_the_newest(tmp_path):
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    (first,) = dumps(out)
    first_epoch = marker_fields(out / ".last_success")[0]
    time.sleep(1.1)
    assert run_backup(out).returncode == 0
    (second,) = [d for d in dumps(out) if d != first]
    old = other_folder(tmp_path, first.name, first.read_bytes(), first_epoch)
    gate_new, gate_old = tmp_path / "gate-new", tmp_path / "gate-old"
    gate_new.touch()
    gate_old.touch()
    new = start_sync_from(tmp_path, out, gate_new, "LATEST")
    stale = start_sync_from(tmp_path, old, gate_old, "LATEST")
    try:
        assert wait_for(Path(f"{gate_new}.arrived"), 30) and wait_for(Path(f"{gate_old}.arrived"), 30)
        gate_new.unlink()  # the newer pointer lands first ...
        new_out, _ = new.communicate(timeout=60)
        gate_old.unlink()  # ... then the older one tries
        old_out, _ = stale.communicate(timeout=60)
    finally:
        for g in (gate_new, gate_old):
            g.unlink(missing_ok=True)
        for p in (new, stale):
            p.kill() if p.poll() is None else None
    assert new.returncode == 0, new_out
    assert stale.returncode == 0, old_out  # its dump is in the bucket; LATEST is not its to move
    assert record(tmp_path, "LATEST")[1] == second.name
    assert remote(tmp_path, first.name).read_bytes() == first.read_bytes()
    fetched, _ = fetch_on_new_server(tmp_path)
    assert Path(fetched.stdout.strip()).read_bytes() == second.read_bytes()


DATA_TIME = re.compile(r"everything recorded before (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)")


def test_V6_4_fetch_states_the_data_time_to_the_second_as_a_lower_bound(tmp_path):
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    assert offsite_sync(tmp_path).returncode == 0
    result, _ = fetch_on_new_server(tmp_path)
    assert result.returncode == 0, result.stderr
    found = DATA_TIME.search(result.stderr)
    assert found, result.stderr
    stamp = time.strptime(found.group(1), "%Y-%m-%dT%H:%M:%SZ")
    assert abs(calendar.timegm(stamp) - int(marker_fields(out / ".last_success")[0])) == 0
    assert "may or may not" in result.stderr


def test_V6_4_entry_made_after_the_stated_time_can_already_be_in_the_dump(tmp_path):
    # Medium: the recovery steps said "enter again everything after this time". An entry
    # booked after it, before the snapshot, is in the dump: re-entering it would double a debt.
    out = tmp_path / "out"
    gate = tmp_path / "gate"
    gate.touch()
    env = {**pg_env(), "BACKUP_DIR": str(out), "GATE": str(gate),
           **shim(tmp_path, "pg_dump", f'touch "$GATE.arrived"\n'
                  f'while [ -e "$GATE" ]; do sleep 0.05; done\nexec "{REAL_PG_DUMP}" "$@"\n')}
    backup = start_backup(env)
    try:
        assert wait_for(Path(f"{gate}.arrived"), 60)  # the marker time is taken; no snapshot yet
        time.sleep(1.1)
        booked = time.time()
        name = f"V6-boundary-{random.randint(0, 10**9)}"
        psql(make_url(os.environ["TEST_DATABASE_URL"]).database,
             f"insert into shops(name) values ('{name}')")
        gate.unlink()
        backup_out, _ = backup.communicate(timeout=120)
    finally:
        gate.unlink(missing_ok=True)
        backup.kill() if backup.poll() is None else None
    assert backup.returncode == 0, backup_out
    assert offsite_sync(tmp_path).returncode == 0
    result, _ = fetch_on_new_server(tmp_path)
    assert result.returncode == 0, result.stderr
    stated = calendar.timegm(time.strptime(DATA_TIME.search(result.stderr).group(1),
                                           "%Y-%m-%dT%H:%M:%SZ"))
    assert stated < booked
    assert dump_has_shop(Path(result.stdout.strip()), name)


def test_V6_temp_folder_left_by_a_killed_upload_is_removed_after_a_day(tmp_path):
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    stale = out / ".tmp.killed1"
    stale.mkdir()
    (stale / "readback").write_bytes(b"x")
    old = time.time() - 3 * 86400
    os.utime(stale, (old, old))
    fresh = out / ".tmp.running"  # a run in progress keeps its folder
    fresh.mkdir()
    time.sleep(1.1)
    assert run_backup(out).returncode == 0
    assert not stale.exists()
    assert fresh.exists()


# ---- V7 verification findings -----------------------------------------------------

def slow_clock(tmp_path: Path) -> dict[str, str]:
    """`date -u +%s` (the dump start time) ticks once every 2 real seconds, from now on;
    every other use of `date` is the real one. Two backups run back to back then start in
    the same second, as two quick `backup.sh once` did in the verifier's drill."""
    time.sleep(1 - time.time() % 1)
    env = shim(tmp_path, "date", f'''
if [ "$#" -eq 2 ] && [ "$1" = "-u" ] && [ "$2" = "+%s" ]; then
  real="$("{REAL_DATE}" -u +%s)"; echo $(( FAKE_T0 + (real - FAKE_T0) / 2 )); exit 0
fi
exec "{REAL_DATE}" "$@"
''')
    return {**env, "FAKE_T0": str(int(time.time()))}


def backups_in_one_second(tmp_path: Path):
    """Two backups back to back, a new shop booked between them."""
    out = tmp_path / "out"
    clock = slow_clock(tmp_path)
    assert run_backup(out, **clock).returncode == 0
    (first,) = dumps(out)
    first_line = (out / ".last_success").read_text().strip()
    name = f"V7-between-{random.randint(0, 10**9)}"
    psql(make_url(os.environ["TEST_DATABASE_URL"]).database,
         f"insert into shops(name) values ('{name}')")
    second_run = run_backup(out, **clock)
    assert second_run.returncode == 0, second_run.stdout + second_run.stderr
    (second,) = [d for d in dumps(out) if d != first]
    return out, first, first_line, second, name


def test_V7_2_two_backups_in_one_second_latest_gets_the_second(tmp_path):
    # Medium: both got the same start second; LATEST kept the first, which lacks the payment
    # booked between them.
    out, first, first_line, second, name = backups_in_one_second(tmp_path)
    epoch_1 = first_line.split()[0]
    old = other_folder(tmp_path, first.name, first.read_bytes(), epoch_1)
    assert sync_from(tmp_path, old).returncode == 0  # the first is delivered first ...
    result = sync_from(tmp_path, out)  # ... then the second
    assert result.returncode == 0, result.stdout
    assert record(tmp_path, "LATEST")[1] == second.name
    assert int(marker_fields(out / ".last_success")[0]) > int(epoch_1)  # distinct, ordered
    fetched, _ = fetch_on_new_server(tmp_path)
    assert dump_has_shop(Path(fetched.stdout.strip()), name)


def test_V7_2_two_backups_in_one_second_delivered_in_reverse_order(tmp_path):
    out, first, first_line, second, name = backups_in_one_second(tmp_path)
    assert sync_from(tmp_path, out).returncode == 0  # the second arrives first ...
    old = other_folder(tmp_path, first.name, first.read_bytes(), first_line.split()[0])
    result = sync_from(tmp_path, old)  # ... the first later
    assert result.returncode == 0, result.stdout
    assert record(tmp_path, "LATEST")[1] == second.name
    fetched, _ = fetch_on_new_server(tmp_path)
    assert dump_has_shop(Path(fetched.stdout.strip()), name)


def test_V7_2_same_second_from_two_sources_is_a_reported_conflict(tmp_path):
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    (dump,) = dumps(out)
    assert sync_from(tmp_path, out).returncode == 0
    latest = remote(tmp_path, "LATEST").read_bytes()
    epoch = marker_fields(out / ".last_success")[0]
    other = other_folder(tmp_path, dump.name.replace(".dump", "-77.dump"),
                         dump.read_bytes() + b"other source", epoch)
    result = sync_from(tmp_path, other)
    assert result.returncode != 0, result.stdout
    assert "conflict" in result.stdout.lower()
    assert remote(tmp_path, "LATEST").read_bytes() == latest
    assert_bucket_consistent(tmp_path)


def test_V7_1_upgrade_repairs_a_latest_left_wrong_by_m15(tmp_path):
    # High: M1.5 could leave LATEST naming our dump with another file's checksum. M1.6 saw the
    # name, said "offsite ok", and the default restore (through LATEST) failed.
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    (dump,) = dumps(out)
    assert sync_from(tmp_path, out).returncode == 0
    epoch, name, size, _ = record(tmp_path, "LATEST")
    wrong = hashlib.sha256(different_same_size(dump.read_bytes())).hexdigest()
    for key in ("LATEST", dump.name + ".sha256"):  # the state M1.5 left behind
        remote(tmp_path, key).write_text(f"{epoch} {name} {size} {wrong}\n")
    (out / ".offsite_success").unlink()
    result = sync_from(tmp_path, out)
    assert result.returncode == 0, result.stdout
    assert record(tmp_path, "LATEST") == marker_fields(out / ".last_success")
    fetched, _ = fetch_on_new_server(tmp_path)  # through LATEST, on an empty disk
    assert fetched.returncode == 0, fetched.stderr
    assert Path(fetched.stdout.strip()).read_bytes() == dump.read_bytes()


def test_V7_1_newer_latest_that_does_not_match_its_dump_is_an_error(tmp_path):
    # "offsite ok" must mean a restore through LATEST works; a LATEST naming a newer dump with
    # a wrong record must not be passed over in silence.
    first, second = two_synced(tmp_path)
    epoch, name, size, _ = record(tmp_path, "LATEST")
    remote(tmp_path, "LATEST").write_text(f"{epoch} {name} {size} {'0' * 64}\n")
    latest = remote(tmp_path, "LATEST").read_bytes()
    old = other_folder(tmp_path, first.name, first.read_bytes(),
                       record(tmp_path, first.name + ".sha256")[0])
    result = sync_from(tmp_path, old)
    assert result.returncode != 0, result.stdout
    assert "LATEST" in result.stdout and name in result.stdout
    assert remote(tmp_path, "LATEST").read_bytes() == latest


def test_V7_3_fetch_points_to_the_recovery_step_with_the_reconciliation_query(tmp_path):
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    assert offsite_sync(tmp_path).returncode == 0
    result, _ = fetch_on_new_server(tmp_path)
    found = re.search(r"recovery step (\d+)", result.stderr)
    assert found, result.stderr
    deploy = (SCRIPTS.parent / "DEPLOY.md").read_text()
    section = deploy[deploy.index("### Recovery after losing the server"):]
    section = section[:section.index("\n## ")]
    step = re.search(rf"^{found.group(1)}\. (.*?)(?=^\d+\. |\Z)", section, re.M | re.S)
    assert step and "from entries" in step.group(1), "the step the message names has no query"


def test_V7_2_a_clock_behind_the_previous_dump_never_stops_backups(tmp_path):
    # Waiting for a later second is bounded: a clock set back must not block backups.
    out = tmp_path / "out"
    assert run_backup(out).returncode == 0
    fields = marker_fields(out / ".last_success")
    fields[0] = str(int(time.time()) + 3600)
    (out / ".last_success").write_text(" ".join(fields) + "\n")
    began = time.time()
    result = run_backup(out)
    assert result.returncode == 0, result.stdout + result.stderr
    assert time.time() - began < 30
    assert "WARNING: the clock" in result.stdout + result.stderr
    assert len(dumps(out)) == 2

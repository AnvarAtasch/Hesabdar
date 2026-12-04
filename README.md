# Nisyə dəftəri bot (M1)

Telegram bot for a shopkeeper who sells on credit. He records who owes what, sees who is
overdue, and gets one-tap reminders to send. No AI in M1: commands and buttons only.

## What it does

| Command | Meaning |
| --- | --- |
| `/borc Fərid 140 2XL köynək, 3XL şalvar` | Record a credit sale (asks to confirm first) |
| `/odenis Fərid 50` | Record a payment |
| `/kim Fərid` | Balance, overdue days and recent entries |
| `/gecikmis` | Overdue customers, plus people who owe but have not paid for 60+ days |
| `/siyahi` | Everyone who owes, biggest first |
| `/yeni Fərid Məmmədov +994501234567` | Add a customer |
| `/sil` | Undo the last entry (adds a reversal, never deletes) |

Rules worth knowing:

- The amount is the first plain number after the name. Sizes like `2XL` are part of the note.
- Two customers with the same first name: the bot shows buttons to pick one.
- Nothing is saved until the owner taps **Yaz**, and the button books exactly what its card shows.
  Tapping twice, tapping again after a lost reply, or after a bot restart never books twice.
- If two cards for the same *new* name are confirmed, the second one asks which customer it is
  instead of silently creating a twin. A real namesake can still be added with one more tap.
- Debts fall due `DEFAULT_DUE_DAYS` (30) days after the sale; the date shown on the card is the date saved.
  Payments settle the debt with the **earliest due date** first; equal due dates in the order they were posted.
- The ledger is append-only, enforced by the database itself. Mistakes are undone with a reversal.
- Only the Telegram ids in `OWNER_TG_IDS` can use the bot, and only in a private chat (silent in groups).
- One entry is at most 1 000 000 000 ₼; names up to 100 characters, notes up to 300.

## Run it

1. Create the bot with @BotFather and copy the token.
2. Find your Telegram id with @userinfobot.
3. `cp .env.example .env` and fill in `BOT_TOKEN`, `OWNER_TG_IDS` and the three database passwords
   (`openssl rand -hex 24` for each).
4. `docker compose up -d --build`
5. Open the bot in Telegram and send `/start`.

The database is not exposed to the internet. The bot connects with a role that can only read and
insert. A `backup` container writes a verified dump to `./backups` every 24 hours, never deletes
older dumps after a failure, and shows as *unhealthy* in `docker compose ps` when the last good dump
is too old, missing or changed (checksum). `scripts/offsite_sync.sh` copies dumps off the server every
hour and is monitored too; `scripts/offsite_fetch.sh` proves the copy in the bucket. Test a restore
before relying on it (see `DEPLOY.md`).

## Develop

```bash
pip install -r requirements-dev.txt
pytest                      # logic tests; database tests are skipped
TEST_DATABASE_URL=postgresql+asyncpg://user@host:5432/throwaway_db pytest   # everything
```

`TEST_DATABASE_URL` must point at a disposable Postgres 16 server (superuser): the tests drop and
rebuild the schema, create scratch databases and the app/backup roles. Some tests call `psql`,
`pg_dump` and `pg_restore`. A password in the URL is enough (`user:password@host`); the tests pass it
on to those tools themselves. Set `REQUIRE_DB=1` in CI so database tests can never be skipped silently.
The backup tests also use `flock` (util-linux, present on Linux; on a Mac those variants are skipped
and the fallback lock is tested instead). The off-server tests use `tests/fake_aws.py` in place of `aws`:
it behaves like S3 for the calls the scripts make (both profiles' permissions, conditional writes, checksum
check on upload, injected 503s). Running the scripts with the real AWS CLI against an S3 emulator is the
stronger check.
GitHub Actions (`.github/workflows/ci.yml`) runs the whole suite on every push and pull request against
PostgreSQL 16 with `REQUIRE_DB=1`, and builds the Docker image.
`tests/test_audit_regressions.py` and `tests/test_audit_pure.py` hold one test per finding of the M1 audit (see `AUDIT_FIXES.md`).

## Layout

```
app/core/         pure logic: money, ledger (balances, overdue, reversals), matching, parsing
app/db/           tables, repositories, Alembic migrations
app/service.py    use-cases that touch the database
app/adapters/     Telegram handlers, keyboards, rendering
app/texts.py      every message the bot sends (Azerbaijani); edit wording here
scripts/          backup, off-server copy and its restore test, restore check, fingerprint, roles
```

Planned next: voice notes (M2), the daily overdue digest with one-tap WhatsApp links (M3),
customer opt-in reminders (M4). See the architecture doc.

# M1 test evidence and missing cases

## Existing suite, independently executed

| Run | Result | Environment |
|---|---|---|
| Default, TEST_DATABASE_URL unset | **51 passed, 16 skipped**, 0.07 s | macOS arm64, CPython 3.11.16 |
| Database enabled | **67 passed, 0 skipped**, 1.76 s | CPython 3.11.16, local PostgreSQL 16.14 |
| Independent fresh database and virtual environment | **67 passed, 0 skipped**, 1.25 s | CPython 3.12.13, PostgreSQL 16.14, same Python and PostgreSQL major versions as the Dockerfiles specify |

Times are pytest's reported test times. Dependencies came from `requirements-dev.txt:1–3` and `requirements.txt:1–6`. The 3.11 run used pytest 9.2.0, pytest-asyncio 1.5.0, aiogram 3.34.0, SQLAlchemy 2.0.58, Alembic 1.20.1 and asyncpg 0.32.0. Each run emitted a pytest-asyncio warning about the unspecified future default for fixture loop scope. Collection, test execution and fixture migrations succeeded. There is no numeric prior result in the supplied tree against which to compare; the default skip behavior in `README.md:38–46` matched both the fixture and the run.

From the project directory, after installing the declared development dependencies into a temporary virtual environment, the equivalent commands are:

```sh
env -u TEST_DATABASE_URL PYTHONDONTWRITEBYTECODE=1 python -m pytest -p no:cacheprovider -q -rs
# Set TEST_DATABASE_URL to a NEW disposable PostgreSQL database before this run.
env PYTHONDONTWRITEBYTECODE=1 TEST_DATABASE_URL="$DISPOSABLE_DATABASE_URL" python -m pytest -p no:cacheprovider -q -rs
```

The audit used a newly initialized local cluster, a private Unix socket, and separate empty databases for the two full runs. It disabled bytecode and pytest cache writes. The session fixture downgrades to base before upgrading even if only logic tests are selected with a database URL set. Revision 0001 drops all business tables on downgrade. `tests/conftest.py:18–38`; `app/db/migrations/versions/0001_initial.py:86–95`.

| Existing module | Cases collected | Coverage established |
|---|---:|---|
| `tests/test_money.py:6–25` | 17 | Ordinary AZN input, sign, minimum qepik, fractional formatting, invalid input |
| `tests/test_parsing.py:6–46` | 10 | Amount position, sizes, currency suffixes, bad input, customer phone parsing |
| `tests/test_matching.py:11–54` | 9 | Aliases, transliteration, ambiguous names, weak matches |
| `tests/test_ledger.py:32–121` | 15 | Balance, due today, partial/FIFO payment, credit, reversals, stale boundary |
| `tests/test_service_db.py:48–136` | 8 | Real schema, undo, ordinary append-only protection, row shape, cross-shop reads and attempted service write |
| `tests/test_bot_flow.py:120–213` | 8 | Real dispatcher, fake Telegram, sale/payment/status/undo, sequential duplicate tap, cancel, owner filtering and escaping |

The bot harness creates shops and users directly and captures outgoing Telegram calls. The fake accepts outgoing message lengths and edits, always builds private chats and does not model delivery delays. It is an appropriate offline seam, but passing this suite alone gives little evidence about message ordering, group audiences, API limits or real container startup. `tests/test_bot_flow.py:26–54,70–116`.

## Independent audit checks

All checks below used temporary scripts, synthetic data and the supplied implementation. They are additional observations, separate from the 67 repository tests.

| Check | Observation |
|---|---|
| Money/settlement oracle | Used seed 32, with 1,000 histories of 20 debts/payments of 1–15 qepik, four reversals each, mixed due dates, and shuffled input. A reference queue represented every qepik as one unit of its debt and discarded one unit per qepik paid. Exact signed balances, per-debt remainders, overdue totals and oldest overdue days agreed in all 1,000. This validates the implemented due-date priority. `app/core/ledger.py:53–57,78–99`. |
| Boundary inputs | Command input of 92233720368547758.08 AZN produced 9223372036854775808 qepik, outside BIGINT. Through the public service the maximum persisted exactly, maximum +1 raised DBAPIError, 1.9 became 1, Decimal(“100.9”) became 100 and True became 1. A direct parse of `1.00000000000000000000000000001` returned 100; the bot's token grammar excludes this fractional input. `app/service.py:48,69–75`; `app/core/parsing.py:17,45–55`; `app/core/money.py:12–20`. |
| Same token and midnight | Two concurrent taps on one save yielded one customer and one 100-qepik debt. Preview dated 2 December showed 1 January due, confirmation dated 3 December stored 2 January. A subsequent cancel event overwrote the receipt with “Ləğv edildi.” `app/adapters/telegram/handlers.py:98,244–275`. |
| Choice delivery order | Two names appeared on the picker. Held the first normal choice's outbound edit at the fake transport, delivered the second edit, then released the first. The card displayed Ali Alpha. Saving it committed Ali Beta. `app/adapters/telegram/handlers.py:215–226,241–268`. |
| Customer creation | Drafted two debts for one previously unknown name before confirming either. Confirmed both in sequence. Two separate customer rows with that name resulted. `app/service.py:59–62`. |
| Concurrent write receipts | Held two independent READ COMMITTED write transactions open for one customer. Opening 100 qepik, debt +200, payment −50. The service returned 300 and 50; a subsequent status read returned 250. Separately, a sale against credit reported “owes −5.50 ₼”. `app/service.py:69–80`; `app/adapters/telegram/render.py:38–46`. |
| Reversal ordering and uniqueness | With 101 debts and reversals of the newest 100, last_undoable returned None while 100 qepik remained. Two concurrent undo calls against a separate live original produced one success and one AlreadyReversed. `app/service.py:83–89,98–116`; `app/db/repos.py:137–149`. |
| Schema lifecycle | Verified head 0001, downgraded a populated disposable database, upgraded and ran Alembic check. Result: “No new upgrade operations detected.” Metadata comparison does not inspect all trigger behavior; the existing append-only tests exercised the three operations. `app/db/migrations/env.py:26–37`; `tests/test_service_db.py:105–115`. |
| Backup and recovery | Ran the backup shell with only the output directory redirected to temporary storage and its sleep replaced by a single iteration. Native PostgreSQL 16 tools produced and restored a good full SQL dump in a fresh database with strict SQL error handling. Source and restore matched at revision 0001, 16 shops, 17 users, 13 customers, 16 entries, raw entry amount sum 109500 qepik, and two user-defined ledger triggers. Compared complete data dumps including sequence values, ignoring generated guard tokens; identical. Raw amount sum is a restore checksum, not a balance. `scripts/backup.sh:9–21`; `DEPLOY.md:71–77`. |
| Dump failure | Pointed the same one-iteration shell at an absent scratch database. pg_dump reported failure, the script logged “backup ok”, and the gzip decompressed to zero bytes. This check needed neither a credential nor a network endpoint. `scripts/backup.sh:13–19`. |
| Docker | Compose config validated using the example settings in a temporary directory. Docker CLI and Compose were installed; the daemon socket was absent. Image build/start, real Telegram polling and off-server restore are unverified. `docker-compose.yml:18–43`; `Dockerfile:8–18`. |

## Missing regression coverage, in order of risk

Each row specifies a public observation or database contract suitable for a first failing test after approval. Policy-dependent expectations require an owner decision.

| Severity / finding | Missing case and acceptance criterion | Existing seam or relevant line |
|---|---|---|
| Critical R1 | Failed producer, compression failure, full disk and rapid restart. Failed runs publish no new success, preserve the last good artifact and emit a detectable failure. Test initial startup before schema migration too. | `scripts/backup.sh:10–21`; `docker-compose.yml:40–43` |
| High F1/F2 | Reverse the delivery order of two normal picker edits. Tapping the resulting card can post only the displayed terms, or requires a fresh confirmation. Race Save/Cancel and cancel after commit. Terminal text must match committed state. | `tests/test_bot_flow.py:36–44,120–132,153–159` |
| High F2 | Inject rollback before commit and delivery failure immediately after commit; replay the same intent across a process restart. First case can be retried, second returns its original receipt, with exactly one durable row. Exercise duplicate inbound command/update separately from duplicate callback. | `app/adapters/telegram/handlers.py:118–131,244–269`; `app/db/migrations/versions/0001_initial.py:47–64` |
| High F3 | Outstanding unknown-name drafts converge on explicit customer identity. Exercise both one real person and two genuine namesakes. Conflicting identity must require re-selection. | `tests/test_bot_flow.py:162–172`; `app/service.py:59–67` |
| High S1/S2 | Authorized owner in private/group chats, unauthorized user, second allowlisted owner, foreign/expired card. Assert outbound destination, callback alert and persistent effects. A second shop or incompatible restored binding must fail closed under the single-shop contract. | `tests/test_bot_flow.py:70–94,189–196,205–213`; `app/db/repos.py:30–47` |
| High S3/S4 | At the migrated database boundary cover mismatched customer, actor, reversal shop/customer/amount/type and self-reference. Verify same-shop valid rows and competing undo still work. Check runtime/backup role grants and complete usable restore with the restricted roles. | `tests/test_service_db.py:93–136`; `docker-compose.yml:21–35` |
| High R2 | Restore an empty/truncated dump and a dump containing a later SQL error; drill must fail even if the entries table exists. Positive case must reconcile all tables, balances, sequence continuation, revision and protections. Exercise a final write before a simulated cutover. | `DEPLOY.md:71–85` |
| Medium F4/F7 | Exact BIGINT limit and limit +1, one qepik, cash strings with excess precision and number-like names; totals across multiple entries greater than one BIGINT. Preview before Baku midnight, save after. Every accepted amount and date must agree with the recorded row. | `tests/test_money.py:6–25`; `tests/test_parsing.py:17–38`; `app/service.py:69–80` |
| Medium F5/A2 | More than 200 rows with a surviving older original; concurrent undo, expired card, Keep followed by a delayed tap, unrelated failure during undo. Preserve original and show the actual result. | `tests/test_service_db.py:77–102`; `app/service.py:83–116` |
| Medium F6 | Concurrent independent confirmations and sale against an existing credit resulting in remaining credit, zero, or debt. Check reply and subsequent status. | `tests/test_bot_flow.py:126–150`; `app/adapters/telegram/render.py:38–46` |
| Medium, finance policy | Equal due dates and creation times with ID tie-break, earlier sale due later, credit before debt, repayment covering several debts, reversal of last payment, 59/60/61 local days, and old paid-up account reopened. Check per-debt allocations and the actual /gecikmis reply, including a customer both overdue and stale appearing once. | `tests/test_ledger.py:44–107`; `app/adapters/telegram/render.py:89–126` |
| Medium A1/S5 | Long notes/names and eight long recent items; every outbound message within platform limits with valid HTML. Fault logs and synthetic dump permissions must meet the chosen confidentiality policy. | `tests/test_bot_flow.py:36–44,199–202`; `app/adapters/telegram/render.py:73–86,152–164` |
| Low A3/A4 | Reject invalid day settings, exercise real clean-install and restart in Compose, verify dependency resolution reproducible, and ensure the database-enabled job cannot silently skip integration tests. | `app/config.py:15–22`; `Dockerfile:8–18`; `tests/conftest.py:21–38` |

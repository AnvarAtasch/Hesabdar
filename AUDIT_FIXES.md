# M1 audit: what was fixed (3 December 2026)

Audit reports: `audit/` (GRILL_REPORT, ARCHITECTURE_REVIEW, SECURITY_REVIEW, TEST_GAPS, REMEDIATION_PLAN; verifications V2 to V8).
Every finding has a regression test (`tests/test_audit_regressions.py`, `tests/test_audit_pure.py`).
They were also run against the audited snapshot. That needed a small test-side compatibility shim
for the old service API (the amount-limit constant and the entry in the save result did not exist yet),
so it is a like-for-like comparison, not an unchanged-suite run: 33 of 37 failed there for the reason
the audit describes, and all pass now. The 4 that also passed on the old code guard behaviour that was
already right and must stay right: a simultaneous double tap books once, an old undo card reverses
exactly its own entry, the largest allowed amount round-trips, and bootstrap is idempotent on an
empty database.

| ID | Finding | Fix | Test |
| --- | --- | --- | --- |
| R1 | Failed `pg_dump` published an empty file, said "backup ok", pruned old dumps | `scripts/backup.sh`: dump and validation checked separately (`pg_restore --list` must show ledger data); publish only then; prune only after success and always keep the newest 7; private files; retry in 1 h; `check` mode = Compose healthcheck | `test_backup_scripts.py` |
| R2 | Restore drill could pass after SQL errors; move could lose writes | `scripts/restore_check.sh` (every error fatal, fingerprint vs live: counts, per-customer balances, sequence, revision, triggers, truncate still refused); `scripts/fingerprint.sql`; DEPLOY.md move procedure stops the bot first and diffs fingerprints | `test_backup_scripts.py`; move rehearsed with real roles |
| F1 | Reordered picker edits: card showed one customer, save booked another | Drafts are immutable snapshots; every pick makes a new token; the chooser is single-use | `test_F1_*` |
| F2 | Cancel after save said "cancelled"; failed save not retryable; lost receipt not recoverable | Card states open/saving/done; draft kept until commit; `entries.intent_id` (unique per shop) = card token, so a replay after restart shows the original receipt and never books twice; cancel checks owner and state | `test_F2_*` (5 tests) |
| F3 | Two pending cards for a new name created two customers | Under the shop write lock the name is re-checked at save; a customer not shown on the card triggers a fresh choice; a real namesake still possible via "new customer" | `test_F3_*` |
| F4 | Due date shown before midnight, different date saved after | Due date computed once at preview, stored in the card, saved as shown; handlers read time from an injectable clock | `test_F4_*` |
| F5 | Undo could not find a live entry behind 100 reversed ones | `repos.last_live_entry`: SQL over the whole ledger (`NOT EXISTS` reversal) | `test_F5_*` |
| F6 | Receipts from overlapping writes did not reconcile; "owes −5.50 ₼" | One advisory write lock per shop (`pg_advisory_xact_lock`) serialises writes; debt receipts say owes / clear / credit | `test_F6_*` |
| F7 | Parser accepted > BIGINT; service accepted 1.9, Decimal, True; long fraction rounded | Integer-only parsing (≤ 10 digits, ≤ 2 decimals, no exponent); `check_amount` (plain `int`, 1 … 1 000 000 000 ₼) at parser and service; `12.345` before the amount is an error, not part of a name | `test_F7_*` |
| S1 | Owner command in a group replied with balances and phones to the group | Middleware: private chats only; silent in groups (callbacks get a private alert) | `test_S1_*` |
| S2 | Bootstrap picked the first of several shops | Refuses to start with more than one shop; advisory lock makes simultaneous first starts create one shop | `test_S2_*` |
| S3 | Entries could reference another shop's customer/user; reversals unchecked | Migration `0002`: composite same-shop foreign keys; trigger validates reversal target (exists, debt/payment, same shop+customer, same amount); migration refuses to run over inconsistent history and lists the rows | `test_S3_*`; upgrade tested on populated 0001 data |
| S4 | App and backup used the Postgres superuser | Roles `nisye_app` (SELECT/INSERT only) and `nisye_backup` (`pg_read_all_data`), created by `scripts/db/10-roles.sh`; one-shot `migrate` service holds the owner password; the app container never sees it | `test_db_roles.py` (bot can post/undo; cannot UPDATE/DELETE/TRUNCATE/DROP or disable triggers/CREATE) |
| S5 | SQL errors could log customer data; dump permissions | `hide_parameters=True`; `umask 077` in backups | `test_S5_*`, `test_good_backup_is_published_private_and_readable` |
| A1 | Messages could exceed Telegram's limit | Name ≤ 100, note ≤ 300 (refused, not truncated); status replies chunked; chunker splits an overlong line | `test_A1_*` |
| A2 | Any integrity error during undo shown as "already reversed" | Check-first under the lock; only the `entries_reverses_id_key` violation maps to AlreadyReversed | `test_A2_*` |
| A3 | Handlers owned transactions/policy | Ledger writes go through `service` (save, undo, add customer, replay); settings validated (`DEFAULT_DUE_DAYS` 1–365, `STALE_DAYS` ≥ 1, real timezone, numeric owner ids). Shop row values are informational; `.env` is the one authority | `test_config_*` |
| A4 | Unpinned dependencies; password in URL; no health signals | `requirements.lock` with hashes (Docker installs `--require-hashes`); DB URL built from parts with escaping; backup healthcheck; `REQUIRE_DB=1` makes CI fail instead of skipping DB tests | `test_config_builds_database_url_safely_from_parts` |

Also: `/sil` cards are bound to the displayed entry, expire after 15 minutes, and "Saxla" ends the card
(a late "Ləğv et" tap does nothing).

## Second round: findings of the M1.1 verification (`audit/V2_VERIFICATION.md`)

All reproduced first as failing tests on M1.1, then fixed.

| Finding | Fix | Test |
| --- | --- | --- |
| Critical R1: in the Compose loop a failed publish still logged "backup ok", refreshed the success marker and passed the healthcheck (bash ignores `set -e` inside a function called with `\|\|`) | `backup.sh` checks every step explicitly (no reliance on `set -e`); marker written only after the dump is in place; `check` also requires a dump file; `LOOP_ITERATIONS` lets tests drive the real loop | `test_V2_R1_failed_publish_is_a_failure_in_every_mode[loop\|once]`, `test_V2_R1_good_loop_iteration_is_healthy` |
| Medium R1: archive with a truncated payload passed the TOC check | `pg_restore --file=/dev/null` reads every data block before publishing | `test_V2_R1_archive_with_truncated_payload_is_not_published` |
| High R2: `--exact` missed changed names, phones, due dates, notes, sequence state | Fingerprint = digest of every row and column of every table (UTC, ISO dates), exact sequence positions, digests of trigger, function, constraint and index definitions (CHECK texts normalised: PostgreSQL re-prints `IN` lists differently after restore) | `test_V2_R2_exact_check_catches_a_changed_customer`, `..._a_moved_sequence` |
| High F5/F6: `created_at` is the transaction start, and the actor lookup ran before the lock, so "last entry" for `/sil` and the tie-break for equal due dates could follow start order instead of posting order | The shop lock is the first statement of every write (actor looked up after it); posting order = `entries.id`, allocated under the lock; ledger, history, undo all order by id; migration `0003` makes `created_at` the insert time (`clock_timestamp()`) | `test_V2_last_posted_entry_is_the_one_committed_last`, `test_V2_equal_due_dates_settle_in_posting_order` |
| Medium F2: replaying a receipt after a restart showed today's balance, not the sale's | Replay computes the position right after that entry (entries with id ≤ it) | `test_V2_replayed_receipt_shows_the_balance_of_that_sale` |
| Medium A1: `/kim` echoed an arbitrarily long query twice | Query capped at 100 characters (refused, not echoed) | `test_V2_long_unknown_kim_query_is_refused_and_fits` |
| S2 (partial): a database holding one shop owned by other people was accepted | Refuses to start if the shop has owners and none of `OWNER_TG_IDS` is among them; adding a second owner still works | `test_V2_bootstrap_refuses_a_single_shop_belonging_to_other_owners` |
| A4 (partial): floating base images | `python:3.12.16-slim-trixie`, `postgres:16.16` (tags checked on Docker Hub) | — |

Left as they are, on purpose, for M1: overview reads the shop's full history (fine at one shop's
scale; add stored balances only if it becomes slow); handlers still open the transaction around a
service call; the bot has no readiness healthcheck (its log shows "Start polling").

## Third round: findings of the M1.2 verification (`audit/V3_VERIFICATION.md`)

18 new tests, run unchanged against M1.2 first (no compatibility shim needed): 14 failed for the reason the
report describes. The 4 that passed are guards: a shop with only staff and no matching owner was already
refused, a real owner may still add a second owner, and two negative off-server tests (failed upload, wrong
size) pass trivially when the script does not exist yet. All 143 pass now.

| Finding | Fix | Test |
| --- | --- | --- |
| Medium R1: `check` said "last good backup 0 min ago" while the newest dump was gone and only an older one was left | `.last_success` is now `<dump start> <file name> <bytes>`; `check` vouches for that one file only: missing or changed size = unhealthy, older dumps never count; prune never deletes it. The M1.2 marker (time only) is not trusted, so after the update the container is unhealthy until its first backup, which runs at start | `test_V3_R1_check_fails_when_the_published_dump_is_gone`, `..._was_changed`, `test_V3_R1_marker_without_a_file_name_is_not_trusted`, `test_V3_R1_check_reports_the_dump_it_vouches_for` |
| Medium R2: `--exact` passed after a schema change that affects future writes (`created_at` default `clock_timestamp()` → `now()`); trigger on/off state not compared | Fingerprint adds every column's type, NOT NULL, default, identity and generation; table kind, persistence and row security; sequence parameters; each trigger's enabled state. `restore_check` fails, even without `--exact`, unless both append-only guards exist **and are switched on** in the copy. A fresh, unchanged copy still passes | `test_V3_R2_exact_check_catches_a_changed_column_default`, `..._column_type`, `..._disabled_guard_on_the_live_side`, `test_V3_R2_restored_copy_with_a_disabled_guard_fails` |
| High (if staff exist) S2: a match with a **staff** member counted as confirming the shop's owner | Only users with role `owner` confirm the shop. A Telegram id that is staff in the database but listed in `OWNER_TG_IDS` is refused (the bot gives everyone in that list full access, so it would be a silent promotion). A shop with users but none of its owners configured is refused | `test_V3_S2_matching_only_a_staff_member_is_refused[2 cases]`, `test_V3_S2_staff_listed_as_owner_is_refused_even_next_to_the_owner`, `test_V3_S2_shop_with_staff_but_no_owner_is_refused`, `test_V3_S2_real_owner_match_still_adds_a_second_owner` |
| Medium R2: off-server copy age depended on two independent daily schedules (up to ~48 h) and nothing checked it | New `scripts/offsite_sync.sh`, run hourly by root cron: `aws s3 sync` (never deletes), then confirms the newest good dump is in the bucket with the right size, and only then writes `.offsite_success`. With `OFFSITE_MAX_AGE_HOURS` set, `check` (Compose healthcheck) fails when the newest **verified** off-server dump holds data older than that. Backup interval and limits are now `.env` settings. DEPLOY.md §4 rewritten, including a monthly restore of a file downloaded from the bucket | `test_V3_offsite_copy_is_verified_and_counted`, `test_V3_missing_offsite_copy_is_unhealthy_when_monitored`, `test_V3_old_offsite_copy_is_unhealthy`, `test_V3_failed_offsite_sync_records_nothing`, `test_V3_offsite_copy_of_the_wrong_size_records_nothing` |

## Fourth round: findings of the M1.3 verification (`audit/V4_VERIFICATION.md`)

10 new tests, run unchanged against M1.3 first: 8 failed for the reason the report describes (the race left one
file, the older dump, exactly as reproduced by the verifier). The 2 that passed are negative tests of the new
download script (failed download, wrong bytes), which pass trivially while the script does not exist. All 153
pass now.

| Finding | Fix | Test |
| --- | --- | --- |
| Medium: two overlapping backups (daily loop + manual `once`) got the same name; the older snapshot, published last, replaced the newer one, and both said "backup ok" | One backup at a time: `flock` on `backups/.backup.lock` (in the postgres image), a lock directory with a pid where `flock` is missing (Mac test machines). A second run waits up to `LOCK_WAIT_SECONDS` (15 min), then fails without publishing. So the newest snapshot is published last, the marker names it, and no dump is overwritten | `test_V4_1_overlapping_backups_keep_the_newer_snapshot[flock\|mkdir]` (newer publishes first, older last), `test_V4_1_backup_that_cannot_get_the_lock_in_time_fails_cleanly` |
| Medium: a dump changed in place at the same length passed the healthcheck and was confirmed off-server | `.last_success` carries the SHA-256 of the archive, taken right after it was read back completely. `check` recomputes it (healthcheck timeout 60 s). `offsite_sync.sh` refuses to confirm a dump whose checksum changed; `.offsite_success` carries the checksum too | `test_V4_2_marker_carries_the_checksum_of_the_verified_dump`, `test_V4_2_same_size_corruption_fails_the_healthcheck`, `test_V4_2_same_size_corruption_is_not_confirmed_off_server` |
| Medium: the monthly restore test needs `s3:GetObject`, which the documented credential did not have | Two profiles: `nisye-offsite` (put + list, used by the hourly upload by default) and `nisye-restore` (get only). New `scripts/offsite_fetch.sh`: downloads the newest confirmed dump with `nisye-restore` into a new private temp file and prints its path only if the download worked **and** the SHA-256 equals the recorded one; otherwise no path, no file, and the restore check in DEPLOY.md does not run. This also proves the bytes in the bucket. DEPLOY.md: profile table, exact commands, recovery after losing the server | `test_V4_3_fetch_uses_the_restore_profile_and_a_fresh_private_file`, `test_V4_3_failed_download_leaves_nothing_and_prints_no_path`, `test_V4_3_downloaded_copy_with_other_bytes_is_rejected` |
| Low: `--exact` did not see a different next id of a sequence that was set but not used yet (`pg_sequences` shows no value then) | The fingerprint reads each sequence's `last_value` and `is_called` from the sequence itself; the next-id check uses both | `test_V4_4_exact_check_catches_a_different_unused_next_id` |

After updating, the M1.3 marker (no checksum) is not trusted: the backup container is unhealthy until its first
backup, which runs at start; run `offsite_sync.sh` once by hand after that.

## Fifth round: findings of the M1.4 verification (`audit/V5_VERIFICATION.md`)

14 new tests, run unchanged against M1.4 first: 10 failed for the reasons the report describes (the bucket
copy of an older dump was replaced by a damaged local file; after two overlapping uploads the marker pointed
at the older dump; an empty lock folder blocked backups). The 4 that passed are negative tests of the download
(wrong bytes, odd names), which fail trivially on M1.4 because it cannot download on an empty disk at all.
The role-script test failed with the password only in `TEST_DATABASE_URL` (reproduced); the defect was in the
test. All 167 pass now, both with a passwordless URL and with the password only in the URL (no `PGPASSWORD`).

| Finding | Fix | Test |
| --- | --- | --- |
| High: after losing the server, recovery needed the dump's name and checksum and a fingerprint from the lost disk; the restore credential could not list the bucket | The bucket now holds everything needed: `<dump>.sha256` next to each dump and `LATEST` naming the newest confirmed one (time, name, size, SHA-256). `offsite_fetch.sh` uses only the bucket and only `s3:GetObject`: it reads `LATEST` (or `<name>.sha256` for an older point), downloads into a new private file in a folder it creates, checks the SHA-256. The monthly restore test now runs exactly this path. DEPLOY.md has a separate "Recovery after losing the server" (one entry point, needs only bucket name, restore credential, bot token, owner id; `restore_check --exact` compares the restored database with the verified dump row for row) and tells to hand those secrets to the owner | `test_V5_1_bucket_holds_the_pointer_and_a_checksum_per_dump`, `test_V5_1_fetch_on_an_empty_disk_gets_the_newest_verified_dump` (also: the restore profile only downloads), `..._a_named_older_dump_on_an_empty_disk`, `..._rejects_other_bytes`, `test_V5_1_fetch_refuses_odd_names[3]` |
| Medium: the hourly sync uploaded the whole folder, so a damaged older local file replaced a good copy in the bucket | `aws s3 sync` is gone. Only the newest dump is uploaded, after its checksum is confirmed, and only if the bucket does not have it yet; an object already there is never replaced (a different file under the same name is an error). DEPLOY recommends bucket versioning | `test_V5_2_upload_never_replaces_a_dump_already_in_the_bucket` (and the old dump is still restorable from the bucket), `test_V5_2_different_file_under_the_same_name_is_not_overwritten` |
| Medium: two overlapping uploads (cron + manual) moved the marker back to the older dump | Uploads hold a lock (`backups/.offsite.lock`), so they never overlap; `LATEST` and `.offsite_success` never move to an older dump than the one already confirmed; markers are written through a unique temp file and one rename | `test_V5_3_overlapping_uploads_never_move_the_pointer_back[flock\|mkdir]` (the newer upload finishes first, the older last) |
| Low: the `mkdir` fallback lock could stay taken (empty folder) after a crash | Shared `scripts/lib.sh` for all three scripts. Without `flock` the lock is a symlink whose target is the holder's pid: it appears and disappears in one step, so there is no empty state; a link to a process that no longer runs is taken over; a live holder is never displaced, and the timeout message names the file to delete if nothing is running. Production still uses `flock` | `test_V5_4_empty_lock_folder_left_by_a_crash_does_not_block`, `test_V5_4_lock_of_a_dead_process_is_taken_over`, `test_V5_4_lock_of_a_live_process_is_respected_and_says_how_to_recover` |
| Low: test portability (no `flock` on a Mac; password only in the URL) | The forced-`flock` variants are skipped where `flock` is missing (the fallback variants still run); the role-script test passes the URL's password to `psql` like the fixture already did. README says both | full suite with the password only in the URL |

Test-side changes to earlier tests: one fake `aws` with the permissions of both profiles now serves all
off-server tests; the V4 profile test asserts that every download uses `nisye-restore` instead of exactly two
downloads, because a fetch now reads the record first and then the dump.

## Sixth round: findings of the M1.5 verification (`audit/V6_VERIFICATION.md`)

The verifier restored M1.5 on a clean install from the bucket alone (real Docker, real AWS CLI, Moto): both
entries back, balance 11,35 ₼, `RESTORE OK`. The four findings are all in the upload script and the recovery text;
app code and migrations are unchanged.

19 new tests (a fault-injection grid among them), run first against unchanged M1.5 scripts: 7 failed for the reasons
in the report, 1 because M1.5 has no temp folder to clean (new here), and the rewritten V3 test below failed too.
The 11 that passed on M1.5 are controls (no failure, identical copy) and the "failure at any step" grid, which M1.5
also survives; they guard the new code. All 186 pass now, with a passwordless URL and with the password only in
the URL.

Root cause of 1 to 3: the script judged the bucket indirectly (a listing whose error it ignored, the size only, a
local marker for "newer") and then wrote unconditionally. Now the bucket decides, with S3 conditional writes.

| Finding | Fix | Test |
| --- | --- | --- |
| High: a 503 on the listing read as "not in the bucket", and the run wrote another file over a published dump; the check and the write were two steps | No listing at all. The dump is written with `put-object --if-none-match "*"`: S3 creates it only if the name is free, atomically, also for two independent senders, and checks its SHA-256 (`--checksum-sha256`). Any other error ends the run, the bucket unchanged | `test_V6_1_failed_or_refused_upload_never_replaces_a_published_dump[1\|2\|3\|None]` (503 at each call), `test_V6_1_two_servers_publishing_one_name_the_first_wins_the_other_fails`, `test_V6_1_a_failure_at_any_step_leaves_a_usable_bucket[1..7]` (every record matches its bytes, `LATEST` never older, a re-run completes) |
| Medium: same name, same size, other bytes: "offsite ok", and `<name>.sha256` and `LATEST` got the other checksum, so no download passed | After the write (new or refused because the name was taken) the object is read back and its SHA-256 compared. Different bytes = error `the bucket holds a DIFFERENT ...`, and no record is written. An identical copy is fine | `test_V6_2_same_size_other_bytes_is_an_error_and_records_stay` (download by `LATEST` and by name still pass), `test_V6_2_publishing_an_identical_copy_again_is_fine_and_changes_nothing` |
| Medium: an old folder without `.offsite_success` moved `LATEST` back | `LATEST` is read from the bucket and replaced only by a newer dump, with `--if-match <ETag>` (or `--if-none-match` when absent); a conflict re-reads it (5 tries). The local marker decides nothing for the bucket | `test_V6_3_an_old_folder_without_upload_record_never_moves_latest_back` (fetch on an empty disk gets the newest), `test_V6_3_two_servers_updating_latest_keep_the_newest` |
| Medium: the recovery text said to re-enter everything after the time shown; that time is a lower bound, and it was shown to the minute | `offsite_fetch.sh` shows the time to the second and says what it means: everything before it is in the dump, entries from that second on may or may not be. DEPLOY recovery step 7: list the restored entries from 15 minutes before that time, check each sale and payment against it, re-enter only the missing ones. The monthly test includes practising this once | `test_V6_4_fetch_states_the_data_time_to_the_second_as_a_lower_bound`, `test_V6_4_entry_made_after_the_stated_time_can_already_be_in_the_dump` (the verifier's drill: an entry booked between the stated time and the snapshot is in the dump) |

The upload keeps its temporary files in one private folder per run; `backup.sh` removes such folders left by a
killed run after a day (`test_V6_temp_folder_left_by_a_killed_upload_is_removed_after_a_day`).

Consequences for the deployment: the upload profile `nisye-offsite` now also needs `s3:GetObject` (to read back and
read `LATEST`), and AWS CLI v2 from 2025 or later (conditional writes). Without either, the hourly run fails with
`offsite FAILED` and changes nothing; monitoring reports it. A bucket filled by M1.5 works as it is (same records);
a `LATEST` left wrong by the M1.5 defect is corrected only from M1.7 on (seventh round).

Test-side changes to earlier tests: the fake `aws` is now `tests/fake_aws.py` (Python; it adds `s3api put-object` /
`get-object` with conditional writes, ETags, NoSuchKey vs AccessDenied, injected 503s and per-key gates), and a
missing key in `aws s3 ls` returns exit code 1 like the real CLI. The V3 "wrong size" test became "a copy that
arrives damaged records nothing" (there is no size check any more; S3's checksum and the read-back replace it).
The V4 profile test ignores downloads made by the upload, which now reads back.

## Seventh round: findings of the M1.6 verification (`audit/V7_VERIFICATION.md`)

The verifier ran M1.6 with the real AWS CLI 2.36.15 and Moto 5.2.6: the CLI accepts `--checksum-sha256` with
`--if-none-match`, Moto enforced the conditional writes (200/412 between two senders, 412 on a stale ETag), a 503
at each of the seven S3 requests left the confirmed restore point intact, and a clean Docker restore recovered both
entries (11,35 ₼). Two cases remained where `offsite ok` did not mean "a restore through `LATEST` works", plus two
text fixes. App code and migrations are unchanged.

7 new tests, run first against unchanged M1.6 scripts: the 4 reproducing the findings failed as reported (with
the verifier's exact symptom: the second same-second dump got the `-<pid>` name and `LATEST` kept the first), the
step-number test failed, and the new bounded-wait guard failed (M1.6 has no wait). The reverse-delivery control
passed on both. All 193 pass now, with a passwordless URL and with the password only in the URL; the upload tests
also pass with the fallback lock.

| Finding | Fix | Test |
| --- | --- | --- |
| High (upgrade from M1.5): `LATEST` named our dump with another file's checksum (left by the M1.5 defect); M1.6 saw the name, said `offsite ok`, and the default restore failed | `LATEST` is compared field by field with the verified record. Our dump with a wrong record is corrected with `--if-match <ETag>` (our bytes were just compared with the bucket's, so ours is the true record). Beyond the report: a `LATEST` naming a **newer** dump is kept only after that dump was downloaded and matched its size and SHA-256; otherwise the run fails and says so. So `offsite ok` now means a restore through `LATEST` works | `test_V7_1_upgrade_repairs_a_latest_left_wrong_by_m15` (fetch through `LATEST` on an empty disk), `test_V7_1_newer_latest_that_does_not_match_its_dump_is_an_error` |
| Medium: two backups in one second got one start time; `-ge` kept the first in `LATEST`, which lacked the payment booked between them | Root cause in `backup.sh`: the start second orders dumps but was not unique per folder. Each dump now starts in a later second than the one in `.last_success` (it waits up to 3 s, under the backup lock), and the file name comes from that same clock reading. In the upload, the same second with another name is reported as a `conflict` (two sources), `LATEST` unchanged. A clock set back never blocks backups: after 3 s it warns and goes on | `test_V7_2_two_backups_in_one_second_latest_gets_the_second` (fetch shows the payment), `..._delivered_in_reverse_order`, `test_V7_2_same_second_from_two_sources_is_a_reported_conflict`, `test_V7_2_a_clock_behind_the_previous_dump_never_stops_backups` |
| Text: the fetch message pointed to recovery step 6; the reconciliation query is in step 7 | Fixed; a test now checks that the step the message names holds the query | `test_V7_3_fetch_points_to_the_recovery_step_with_the_reconciliation_query` |
| Text: DEPLOY said a failed run leaves "nothing half done"; a 503 can leave the new dump, and its `.sha256`, in the bucket | DEPLOY describes the real state: the confirmed `LATEST` and its dump stay restorable, the new objects may be there without `LATEST`, the next run finishes. New "When the upload reports an error" runbook (`DIFFERENT`, `conflict`, broken `LATEST`), and the exact IAM policy JSON for both profiles, matching the calls the scripts make | covered by `test_V6_1_a_failure_at_any_step_leaves_a_usable_bucket[1..7]` |

The test clock for the same-second case is a `date` shim whose `date -u +%s` ticks every 2 real seconds (all other
`date` calls are real). Upgrading from M1.6 needs no AWS change; from M1.5 see the sixth round.

## Eighth round: findings of the M1.7 verification (`audit/V8_VERIFICATION.md`)

The verifier confirmed the M1.7 fixes with the real AWS CLI 2.36.15, Moto 5.2.6 and PostgreSQL 16.16 in Docker:
the `LATEST` left wrong by M1.5 is repaired, a second backup in the same second keeps the payment booked between
the two, a same-second conflict is reported, and a restore through `LATEST` into an empty database returned all
three entries (`RESTORE OK`). 193/193 in both authentication modes; 6 of the 7 V7 tests fail on M1.6 as stated.

Agreed rule from here on (with Anvar): until Rufat's pilot, only findings that threaten money, data or security,
or that Rufat would see, are fixed; the rest goes to the backlog below.

| Finding | Decision |
| --- | --- |
| Medium: the manual repair of a broken `LATEST` (DEPLOY.md) used an unconditional copy; an upload finishing meanwhile was rolled back to an older dump | Fixed in the text: the repair now starts by stopping uploads (cron line commented, other servers stopped) and waiting for the running one (`flock` on the upload lock), and ends by re-enabling and running the upload, which moves `LATEST` on if this server has a newer dump. No code change; a procedure, so no automated test |
| Low: DEPLOY's description of the bucket after an error is still too absolute (a conflict leaves the competing dump and its record; a failed local marker write can follow a successful `LATEST` update) | Backlog |
| Low: if `.offsite_success` is a directory, `mv` puts the marker inside it and the run says `offsite ok` (the healthcheck still reports no confirmed copy, the bucket is fine) | Backlog |
| Architecture doc: mention the clock-behind exception to strictly increasing start seconds | Backlog |

## Still open: decisions for the owner (Rufat), not code defects

1. **Which debt does a payment close first?** Now: the one with the **earliest due date** (README fixed to say so).
   Alternative: the oldest sale. Only differs if due dates stop being "sale + 30 days".
2. **Stale clock.** Now: days since the last payment (or the first debt if never paid). A customer who paid
   everything 90 days ago and buys again today shows as "no payment for 90 days" at once. Alternative:
   count from the start of the current unpaid period.
3. **Namesakes.** The chooser shows names only. Show the phone next to the name? (Needs phones entered.)
4. **How much data may be lost if the server dies?** Daily dump + hourly off-server copy = up to about
   25 hours. Every 6 hours = about 7 hours: three `.env` settings (DEPLOY.md §4).
5. **Who may undo?** Now: only the owner who opened the `/sil` card, within 15 minutes.

## Not verified here

The M1.6 verifier ran the upload and download with the real AWS CLI 2.36.15 against Moto 5.2.6, including
competing senders, a 503 at each request and a clean Docker restore. The M1.7 changes (record comparison and repair
of `LATEST`, check of a newer `LATEST`, ordered start seconds, conflict report) are tested here on PostgreSQL 16 with
the real scripts and `tests/fake_aws.py` only; not yet with the real CLI or in Docker. Moto accepted an upload whose
`--checksum-sha256` was wrong, so S3's own rejection is unverified; the read-back comparison catches such bytes
either way, but a wrong object would then occupy its name until removed by hand. To verify in a real AWS test
bucket with synthetic data: that rejection, the IAM policies in DEPLOY.md, versioning, and recovery into an empty
database. Not verified at all: real Telegram delivery. Failure alerts reach nobody yet: the healthcheck only marks the
container unhealthy (admin alerts are planned for M4 in the architecture). Azerbaijani wording of the new messages
(`app/texts.py`: `TOO_LONG`, `CHOOSE_AGAIN`, `SAVED_DEBT_CLEAR`, `SAVED_DEBT_CREDIT`, `ALREADY_SAVED`, `SAVING_NOW`,
`PRIVATE_ONLY`) should be checked by Rufat.

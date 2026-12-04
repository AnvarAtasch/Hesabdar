# Deploying to AWS (instructions for the person or agent doing it)

Goal: run the bot on one small AWS server, using AWS credits, in a way that can be moved to
another provider later in about an hour. Everything runs in Docker Compose, so the server
is just "Linux with Docker".

**Ask the owner before creating anything that costs money, and before any step marked CONFIRM.**
Never print, log or commit `.env`, bot tokens, database passwords or AWS keys.

## 0. Prerequisites (the owner provides)

- The bot token from @BotFather.
- The owner's Telegram id (@userinfobot). The shop owner's id goes in `OWNER_TG_IDS`.
- An AWS account with credits. Check Billing → Credits that they apply to the service you choose
  (some promotional credits do not cover every service) and note the expiry date.

## 1. Guard rails first

1. **CONFIRM, then set a monthly budget alert** (for example $10) with alerts to the owner's email, so a
   mistake or expired credits are noticed early. Use AWS Budgets.
2. Prefer an IAM user or role limited to the one service in use over the account root.

## 2. Create the server

Use Amazon Lightsail (flat price, simple) or EC2. Either is fine; do not use managed databases or
other AWS-specific services, because portability is the point.

- Size: **at least 2 GB RAM** (Postgres, the bot and the backup job run on it; 0.5 GB is too small).
  List the real options with `aws lightsail get-bundles` and `aws lightsail get-blueprints`, pick the
  cheapest bundle with 2 GB RAM and a current Ubuntu LTS blueprint, and tell the owner the monthly
  price. **CONFIRM before creating.**
- Region: any; the bot only makes outgoing connections to Telegram. A European region is fine.
- Networking: the bot uses long polling, so **no inbound ports are needed except SSH (22)**. Restrict SSH to
  the owner's IP if it is stable, or use key-only login. Do not open 5432 or any other port.
- Attach a static IP only if needed for SSH convenience.

## 3. Install Docker and the app

On the server:

```bash
sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"   # log out and in again
```

Copy the project folder to the server (scp or git), then in the project folder:

```bash
cp .env.example .env
# Fill BOT_TOKEN and OWNER_TG_IDS. Generate the three database passwords, all different:
#   openssl rand -hex 24      (once each for POSTGRES_PASSWORD, APP_DB_PASSWORD, BACKUP_DB_PASSWORD)
chmod 600 .env
docker compose up -d --build
docker compose ps                 # migrate: exited (0); postgres, app, backup: running
docker compose logs -f app        # expect "Start polling"; Ctrl-C to leave
```

Check: the owner sends `/start` to the bot **in a private chat** and gets the help text; a second Telegram
account is refused; the bot stays silent in groups (by design: ledger data never goes to a group).

Database identities (created automatically on the first start, see `scripts/db/`):

| Who | Role | Can |
| --- | --- | --- |
| `migrate` job | `nisye` (owner) | create and change the schema; runs once per `up`, then exits |
| bot | `nisye_app` | read and insert only: no update, no delete, cannot touch the append-only triggers |
| backup job | `nisye_backup` | read only |

## 4. Backups (do not skip: this is a money ledger)

The `backup` container writes `./backups/nisye-<UTC time>.dump` every 24 hours (owner-only files).
A dump only counts if `pg_dump` succeeded **and** the archive reads back; a failed run publishes nothing,
logs `backup FAILED`, retries in an hour, and never deletes older dumps. The newest 7 are always kept;
older ones go after 30 days.

`backups/.last_success` names the one dump that last succeeded, with its size and SHA-256 taken right after the
archive was read back. `docker compose ps` shows the backup container **unhealthy** when that dump is older than
26 hours, missing, or changed in any byte; older dumps in the folder never make it look healthy. Only one backup
runs at a time: a manual `backup.sh once` during the daily run waits for it (up to 15 minutes), so a newer dump is
never replaced by an older one. Each dump starts in a later second than the one before (a run waits up to 3 seconds
for that), because the start time decides which dump is the newest, also in the bucket. Look after every login:

```bash
docker compose ps
docker compose exec backup bash /scripts/backup.sh check   # e.g. "last good backup 40 min ago: nisye-....dump"
```

### Off-server copy

The dumps above are on the same server, so they do not survive losing the server. Add an off-server copy:

1. Create a private S3 bucket (block public access) and install **AWS CLI v2** on the server, a release from 2025
   or later: the upload uses S3 conditional writes (`--if-none-match`, `--if-match`). An older CLI stops with
   "Unknown options" and changes nothing. Make **two** credentials and store each as a profile for root:

   | Profile | Allowed on `s3://<bucket>/nisye/` | Used by |
   | --- | --- | --- |
   | `nisye-offsite` | `s3:PutObject`, `s3:GetObject`, `s3:ListBucket` (no delete) | hourly upload |
   | `nisye-restore` | `s3:GetObject` (read only, no listing needed) | restore test, recovery |

   The upload profile reads back what it wrote and reads `LATEST`, to check them; the server holds the same data
   anyway. `s3:ListBucket` lets S3 say "no such file" instead of "access denied" for a dump not uploaded yet.
   The bucket is used for nothing else. IAM policies (replace `<bucket>`; nothing else is granted, so no delete
   and no change to the bucket's settings):

   ```json
   {"Version": "2012-10-17", "Statement": [
     {"Effect": "Allow", "Action": ["s3:PutObject", "s3:GetObject"], "Resource": "arn:aws:s3:::<bucket>/nisye/*"},
     {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::<bucket>"}
   ]}
   ```

   ```json
   {"Version": "2012-10-17", "Statement": [
     {"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::<bucket>/nisye/*"}
   ]}
   ```

   The first is `nisye-offsite` (on an EC2 server it can be the instance's role instead of a key on disk), the
   second `nisye-restore`. The restore credential must not live only on this server: recovery needs it when the
   server is gone.

   `sudo aws configure --profile nisye-offsite`, then `sudo aws configure --profile nisye-restore`.
   Recommended: turn on **versioning** for the bucket, so even a misused upload credential cannot destroy an old
   copy (cost: only the storage of old versions; add a lifecycle rule to expire them after 90 days).
   Give the owner the bucket name and the `nisye-restore` credential for their password manager: recovery
   needs them when this server is gone.
2. Run the upload once by hand and expect `offsite ok`:
   `sudo env AWS_PROFILE=nisye-offsite /path/to/project/scripts/offsite_sync.sh /path/to/project/backups s3://<bucket>/nisye`
3. Run it **every hour** from root's crontab (`sudo crontab -e`), so a new dump leaves the server within an hour:
   `17 * * * * AWS_PROFILE=nisye-offsite /path/to/project/scripts/offsite_sync.sh /path/to/project/backups s3://<bucket>/nisye >> /var/log/nisye-offsite.log 2>&1`
4. Turn on monitoring: `OFFSITE_MAX_AGE_HOURS=27` in `.env`, then `docker compose up -d backup`.
   From then on the container is unhealthy when the newest dump **verified in the bucket** holds data older than 27 hours.

The script uploads only the newest good dump, and only after checking that it still has the SHA-256 recorded when
it was verified (a damaged file is never uploaded). What is in the bucket is decided by the bucket itself, not by a
listing or local notes:

- the dump is written "only if this name is free" (S3 decides this in one step, also when two servers upload at
  once), S3 checks the SHA-256 of what arrives, and the script reads it back. If the name already holds **other
  bytes**, the run fails with `the bucket holds a DIFFERENT ...` and changes nothing; look at both files before
  doing anything (usually two servers, or an old copy of the backups folder, upload to one bucket);
- next to each dump it puts `<dump>.sha256`; `LATEST` is read from the bucket and replaced only by a newer dump,
  and only if nobody changed it meanwhile, so it never moves back, whichever server or folder uploads. Both
  hold the dump's time, size and SHA-256, so the bucket alone is enough to find and check a dump;
- a failed run ends with `offsite FAILED`. It never changes what was already confirmed: `LATEST` still names the
  previous dump, which stays restorable. It may leave the new dump, and its `<name>.sha256`, in the bucket with no
  `LATEST` pointing at them yet; the next run checks them and finishes the job;
- `offsite ok` means that a restore through `LATEST` works: if `LATEST` names our dump with a wrong record, the run
  corrects it; if it names a newer dump, that dump is checked against it first.

Two runs from one folder never overlap. Only at the end it records the dump in `backups/.offsite_success`.

**When the upload reports an error** (nothing in the bucket was changed or deleted in any of these cases; never
delete objects to "fix" it):

- `the bucket holds a DIFFERENT <name>`: another file is already published under that name. Usually two servers, or
  an old copy of the backups folder, upload to one bucket. Download the bucket's copy
  (`offsite_fetch.sh ... <name>`) and look at both before doing anything.
- `conflict: LATEST names ... same second`: two sources upload to this bucket. Only one server may upload to one
  prefix; stop the other one.
- `LATEST names the newer ... does not match`: `LATEST` is broken. Repair it with **no upload running**, or an
  upload could publish a newer dump while you work and your repair would point `LATEST` back at an older one:
  1. Stop uploads: in `sudo crontab -e` put `#` before the `offsite_sync.sh` line. If another server uploads to
     this bucket, stop it there too. Then wait until no upload runs: `sudo flock backups/.offsite.lock true`
     returns when the current one has finished.
  2. Find the newest dump that downloads cleanly, trying names from the newest down:
     `sudo env AWS_PROFILE=nisye-restore scripts/offsite_fetch.sh backups s3://<bucket>/nisye <name>`.
  3. Point `LATEST` at it by copying its record:
     `sudo aws s3 cp --profile nisye-offsite s3://<bucket>/nisye/<name>.sha256 s3://<bucket>/nisye/LATEST`.
  4. Remove the `#` again, run `offsite_sync.sh` by hand and expect `offsite ok` (it moves `LATEST` on to this
     server's newest dump if that is newer).

**How much can be lost.** If the server is lost, everything since the newest off-server dump is gone: with the
defaults up to about 25 hours. This is the owner's decision. For about 7 hours instead, set in `.env`:
`BACKUP_INTERVAL_SECONDS=21600`, `BACKUP_MAX_AGE_HOURS=8`, `OFFSITE_MAX_AGE_HOURS=8`, then `docker compose up -d backup`.

### Test a restore

**Before the owner relies on the bot**, and after any change to backups:

```bash
docker compose exec backup bash /scripts/backup.sh once           # a fresh dump, now
docker compose exec backup cat /backups/.last_success             # its name is the second field
docker compose exec postgres bash /scripts/restore_check.sh /backups/<that file> --exact
```

It restores into a throwaway database with every error fatal, checks that the append-only guards exist and are
switched on, then compares with the live database: every row, per-customer balances, sequence positions, table
and column definitions (types, NOT NULL, defaults), triggers, functions, constraints, indexes and the migration
revision. Then it drops the copy. Only `RESTORE OK` is a pass. (`--exact` needs no writes between the dump and
the check; if the owner was using the bot at that moment, run it again.)

Once a month, and before a move, prove the off-server copy itself, with the read-only profile (from the
project folder):

```bash
f="$(sudo env AWS_PROFILE=nisye-restore scripts/offsite_fetch.sh backups s3://<bucket>/nisye)" \
  && docker compose exec postgres bash /scripts/restore_check.sh "/backups/$(basename "$f")"
sudo rm -f backups/.offsite-check.*
```

`offsite_fetch.sh` uses the bucket only, exactly as a recovery would: it reads `LATEST`, downloads that dump into a
new private temp file (a dot name, never uploaded), and prints its path only if the download succeeded **and** its
SHA-256 equals the recorded one; otherwise it prints nothing, leaves no file, and the restore check does not run.
Only `RESTORE OK` is a pass. Forgotten downloads are deleted after a day. Once, practise recovery step 7 with it:
take the time it prints and find the entries made around that time in the bot.

### Recovery after losing the server

This is different from a planned move (section 5): nothing from the old disk is needed. You need the bucket name,
the `nisye-restore` credential, the bot token and the owner's Telegram id (all in the owner's password manager).

1. If the old server might still be running, revoke the bot token in @BotFather (`/revoke`) and use the new one:
   two servers must never poll with one token.
2. New server: sections 2 and 3 up to and including `chmod 600 .env` (new database passwords are fine), then
   `sudo aws configure --profile nisye-restore`. **Do not start the app yet.**
3. From the project folder, get the newest verified dump (the record in `LATEST` names it and its SHA-256):

   ```bash
   f="$(sudo env AWS_PROFILE=nisye-restore scripts/offsite_fetch.sh backups s3://<bucket>/nisye)" && echo "$f"
   ```

   No path printed = stop; the message says why. For an older restore point, add its name (`nisye-<UTC time>.dump`,
   visible in the AWS console) as a third argument; it is checked against its own `<name>.sha256`.
   Write down the time in the message (UTC, to the second). Everything recorded **before** it is in the dump;
   entries from that second on **may or may not** be: the snapshot is taken a moment after that time (step 7).
4. Restore it into the new, empty database:

   ```bash
   docker compose up -d postgres          # creates the roles; wait until `docker compose ps` says healthy
   docker compose exec postgres pg_restore --exit-on-error --single-transaction --no-owner -U nisye -d nisye "/backups/$(basename "$f")"
   ```

5. Check the database against the verified dump, row for row; only `RESTORE OK` is a pass:

   ```bash
   docker compose exec postgres bash /scripts/restore_check.sh "/backups/$(basename "$f")" --exact
   ```

6. `docker compose up -d --build`, then set up section 4 again (backups, both profiles, hourly upload, monitoring).
7. Bring back what the dump lacks, **one entry at a time, never "everything after the time"**: re-entering an entry
   that is already there doubles a debt or a payment. List what the restored journal holds from shortly before
   the time in step 3 (Baku time in the list):

   ```bash
   docker compose exec postgres psql -U nisye -d nisye -c "
     select e.id, e.created_at at time zone 'Asia/Baku' as baku_time, c.name, c.phone, e.kind,
            (e.amount_qepik / 100.0)::numeric(14,2) as azn, e.reverses_id
     from entries e join customers c on c.id = e.customer_id
     where e.created_at >= timestamptz '<time from step 3>' - interval '15 minutes'
     order by e.id"
   ```

   With the owner, take every sale and payment since that time (receipts, notes, the messages sent to the bot)
   and look for each in this list: same customer, kind and amount. Enter again only those that are not there.

## 5. Updating and moving later

- **Update:** copy the new code, then `docker compose up -d --build`. The `migrate` job applies new migrations
  before the bot starts. If a migration refuses to run because of inconsistent rows, stop and show the owner
  the listed rows; never edit ledger history to make it pass.
- **Upgrading an install made before the database roles existed:** add `APP_DB_PASSWORD` and
  `BACKUP_DB_PASSWORD` to `.env`, run `docker compose up -d postgres`, then
  `docker compose exec postgres bash /docker-entrypoint-initdb.d/10-roles.sh`, then `docker compose up -d --build`.
- **Move to another server/provider** while the old one still works (if it is gone, see "Recovery after losing the
  server" in section 4). One polling client per token: never run the bot on two servers at once.
  1. Old server: `docker compose stop app`. From now on nothing can write.
  2. Old server: `docker compose exec backup bash /scripts/backup.sh once`, then save the fingerprint:
     `docker compose exec -T postgres psql -U nisye -d nisye -XqAt -F ' = ' -f /scripts/fingerprint.sql > fingerprint-old.txt`
  3. Copy the project folder, `.env` (keep `chmod 600`), the newest dump and `fingerprint-old.txt` to the new server
     (dump into its `backups/`).
  4. New server: `docker compose up -d postgres` (creates the roles), then restore into the empty database:
     `docker compose exec postgres pg_restore --exit-on-error --single-transaction --no-owner -U nisye -d nisye /backups/<dump>`
  5. New server: `docker compose exec -T postgres psql -U nisye -d nisye -XqAt -F ' = ' -f /scripts/fingerprint.sql > fingerprint-new.txt`
     and `diff fingerprint-old.txt fingerprint-new.txt` must print nothing. If it differs, stop; the old server is still intact.
  6. New server: `docker compose up -d --build`. Old server: `docker compose down` (keep its volume until the owner
     confirms everything is there).
- Calendar the date the AWS credits expire and move two to three weeks before it.

## 6. Hand back to the owner

Report: server size and monthly price, region, where backups go, how many hours of entries a lost server can
cost (section 4), budget alert amount, credit expiry date, that `restore_check.sh --exact` printed `RESTORE OK`
for a local dump **and** for one fetched from the bucket, and the output of `backup.sh check` with off-server
monitoring on. Do not include any secrets in the report. Hand the secrets needed for recovery (bot token, bucket
name, `nisye-restore` credential) to the owner separately, for their password manager.

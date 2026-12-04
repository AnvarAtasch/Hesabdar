# AWS setup plan for the admin agent (Codex)

Version for code release **M1.7.1**. Owner of the decisions: Anvar. Owner of the code: Claude.
This plan says exactly what to build in AWS, in which order, and how each step is accepted.
`DEPLOY.md` stays the source of truth for the commands inside the server; this plan adds the AWS
side, the order, the gates and the evidence.

## Rules for the whole job

1. **Gates.** Stop at every gate (G0 to G3) and wait for Anvar's explicit "yes" in chat. Never create a
   paid resource before G0. Never put real customer data on the server before G3.
2. **Secrets never pass through a transcript.** No access key, bot token, database password or `.env` line is
   printed, pasted, logged or committed. Commands that create secrets write them to a `chmod 600` file that
   you never `cat` (see 2.3). If a secret is ever printed, report it and rotate it at once.
3. **Do not change the application or its scripts.** If something in the code or in `DEPLOY.md` looks
   wrong, stop that step and report it with the exact command, output (secrets removed) and file/line.
   Claude fixes code; you fix infrastructure.
4. **Synthetic data only** until G3: a separate test bot, fake customers, small amounts.
5. **Least privilege.** Work as an IAM admin user with MFA (or IAM Identity Center), never as root.
   Create no long-lived admin keys on the server.
6. **Evidence.** Keep `audit/AWS_SETUP_REPORT.md`: per step what you did, the resource names/ARNs, the
   verification command and its result (secrets removed), and any deviation from this plan.
7. **Defaults** (change only if Anvar says so): region `eu-central-1` (Frankfurt), Lightsail bundle
   Small-2GB (2 GB RAM, about $12/month), Ubuntu 24.04 LTS, budget alert $20/month.

## Inputs to collect from Anvar before starting

- Confirmation of the defaults above (region, bundle, budget amount).
- An IAM admin identity for you with MFA (not root).
- His public SSH key, and his current public IP (for the SSH firewall rule).
- A **test bot** token from @BotFather (not Rufat's bot) and his own Telegram id, for the drill.
- Who receives backup-failure alerts (Anvar, Rufat, or both). Alerting code is not built yet: see Phase 5.
- Archive `nisye-bot-m1.7.1.zip`; check its SHA-256 against the value Claude gave and record it.

---

## Phase 0. Account hygiene (no cost)

1. Anvar enables MFA on the root user and confirms root has no access keys.
2. Create an AWS Budgets monthly cost budget, $20, email alerts to Anvar at 50%, 80% and 100% of actual
   cost and at 100% of forecast.
3. Read Billing → Credits: remaining amount, expiry date, and whether they cover Lightsail and S3. Record it.

**Accept:** `aws iam get-account-summary` shows `AccountMFAEnabled: 1` and `AccountAccessKeysPresent: 0`;
`aws budgets describe-budgets --account-id <id>` lists the budget; credits expiry is in the report.

### Gate G0: Anvar approves creating the paid resources below (server about $12/month, S3 cents).

---

## Phase 1. Two S3 buckets: drill and production

Create both now; the drill bucket is deleted in Phase 6. Names: `nisye-drill-<random>` and
`nisye-backups-<random>` (lowercase, globally unique, no personal names). For **each** bucket:

1. Region `eu-central-1`.
2. Block Public Access: all four settings on.
3. Object Ownership: Bucket owner enforced (ACLs disabled).
4. Default encryption: SSE-S3.
5. Versioning: Enabled.
6. Lifecycle rule for the whole bucket: expire **noncurrent** versions after 90 days; abort incomplete
   multipart uploads after 7 days. Do **not** expire current versions (dumps are tens of KB; the owner
   decides retention later).
7. Bucket policy that denies any request without TLS:

   ```json
   {"Version": "2012-10-17", "Statement": [{
     "Sid": "DenyInsecureTransport", "Effect": "Deny", "Principal": "*", "Action": "s3:*",
     "Resource": ["arn:aws:s3:::<bucket>", "arn:aws:s3:::<bucket>/*"],
     "Condition": {"Bool": {"aws:SecureTransport": "false"}}}]}
   ```

**Accept (each bucket):** `get-public-access-block` (4× true), `get-bucket-ownership-controls`,
`get-bucket-encryption` (AES256), `get-bucket-versioning` (Enabled), `get-bucket-lifecycle-configuration`,
`get-bucket-policy`.

## Phase 2. IAM: two users with the exact policies from DEPLOY.md

1. Create IAM users `nisye-offsite` and `nisye-restore`, **no console access**.
2. Attach inline policies exactly as in `DEPLOY.md` §4 ("IAM policies"), with `<bucket>` = the **drill**
   bucket for now:
   - `nisye-offsite`: `s3:PutObject`, `s3:GetObject` on `<bucket>/nisye/*`; `s3:ListBucket` on `<bucket>`.
   - `nisye-restore`: `s3:GetObject` on `<bucket>/nisye/*`.
   Nothing else: no delete, no bucket settings.
3. Create one access key per user without printing it:

   ```bash
   umask 077
   aws iam create-access-key --user-name nisye-offsite > ~/nisye-offsite-key.json   # never cat this file
   aws iam create-access-key --user-name nisye-restore > ~/nisye-restore-key.json
   ```

   The files go to the server in Phase 4 and are deleted afterwards. The restore key file is also handed to
   Anvar for his password manager (recovery needs it when the server is gone).

**Accept** (run with each user's key, against the drill bucket, prefix `nisye/`):

| Call | `nisye-offsite` | `nisye-restore` |
| --- | --- | --- |
| `put-object nisye/iam-probe` | allowed | AccessDenied |
| `get-object nisye/iam-probe` | allowed | allowed |
| `get-object nisye/does-not-exist` | NoSuchKey | AccessDenied |
| `delete-object nisye/iam-probe` | AccessDenied | AccessDenied |
| `put-bucket-versioning` (Suspended) | AccessDenied | AccessDenied |
| `put-object` outside `nisye/` | AccessDenied | AccessDenied |

## Phase 3. Lightsail server

1. Import Anvar's public SSH key as a Lightsail key pair.
2. Create the instance: Ubuntu 24.04 LTS, bundle Small-2GB (confirm the price with
   `aws lightsail get-bundles` and report it), zone `eu-central-1a`, name `nisye-prod`, that key pair.
3. Create and attach a static IP (free while attached).
4. Firewall (IPv4 and IPv6): delete the default HTTP rule; allow **only TCP 22 from Anvar's IP**. No other
   inbound port, never 5432.
5. Automatic snapshots: **off** by default (the database has its own verified backups); turn on only if Anvar
   asks.
6. On the server: confirm password login is off (`sshd -T | grep passwordauthentication` → no), unattended
   upgrades are active, timezone UTC; add a 1 GB swap file (image builds on 2 GB RAM).
7. Install Docker as in `DEPLOY.md` §3, and **AWS CLI v2 from the official installer** (not the Ubuntu
   package). It must be a 2025 or newer release (`aws --version`); the upload uses conditional writes.
   Check that `flock` exists (`util-linux`).

**Accept:** only port 22 open (`aws lightsail get-instance-port-states`); `docker compose version`;
`aws --version`; `free -h` shows swap; SSH works with the key only.

## Phase 4. Application with the test bot (synthetic data)

1. Copy the archive to the server, check its SHA-256, unpack to `/srv/nisye-bot`.
2. Follow `DEPLOY.md` §3 exactly. `.env`: the **test** bot token, `OWNER_TG_IDS` = Anvar's id, three generated
   database passwords, `chmod 600 .env`. Fill `.env` on the server with an editor; never echo values.
3. Run the test suite once on the server, against a throwaway PostgreSQL container on an internal Docker
   network (README "Tests"): expect `193 passed`, 0 skipped, with `REQUIRE_DB=1`. Remove the throwaway
   container afterwards.
4. AWS profiles for root, from the key files, without printing:

   The secret must not appear on a command line (`sudo` logs command lines), so it goes through a pipe:

   ```bash
   sudo apt-get install -y jq
   sudo install -d -m 700 /root/.aws
   for p in nisye-offsite nisye-restore; do
     jq -r --arg p "$p" '"[\($p)]\naws_access_key_id = \(.AccessKey.AccessKeyId)\naws_secret_access_key = \(.AccessKey.SecretAccessKey)\n"' \
       "$p-key.json" | sudo tee -a /root/.aws/credentials >/dev/null
     sudo aws configure set region eu-central-1 --profile "$p"
   done
   sudo chmod 600 /root/.aws/credentials
   ```

   Then `shred -u` both key files on the server, and on your machine once Anvar confirms the restore key is in
   his password manager.
5. Off-server copy as in `DEPLOY.md` §4: first upload by hand (expect `offsite ok`), then the hourly root
   cron line, then `OFFSITE_MAX_AGE_HOURS=27` in `.env` and `docker compose up -d backup`.

**Accept:** `docker compose ps` (migrate exited 0; postgres, app, backup running, backup healthy); the
test bot answers Anvar in Telegram (this is the first real Telegram check); `backup.sh check` reports both
the local and the off-server copy; the drill bucket holds a dump, its `.sha256` and `LATEST`.

## Phase 5. Drill on real S3 (synthetic data)

1. **Ledger through the real bot.** Anvar, in the test bot: a debt of 17.89 for a test customer, a payment of
   6.54, one undo of a further test entry. Expected balance 11.35. Record the bot's replies.
2. **Backup and upload.** `backup.sh once`, then `offsite_sync.sh` by hand → `offsite ok`.
3. **Real-S3 checks the emulator could not prove:**
   - an upload with a wrong `--checksum-sha256` to `nisye/checksum-probe` is refused (`BadDigest`) and no
     object exists afterwards;
   - running `offsite_sync.sh` again changes nothing (same dump, `LATEST already points`);
   - with versioning on, `list-object-versions` shows no unexpected versions of dumps.
4. **Monthly test path** (`DEPLOY.md` §4 "Test a restore"): `offsite_fetch.sh` + `restore_check.sh` →
   `RESTORE OK`; also `restore_check.sh --exact` on a fresh local dump → `RESTORE OK`.
5. **Full recovery rehearsal on a second, temporary server.** Create a temporary Lightsail instance (same
   bundle, delete it the same day; billed by the hour). Follow `DEPLOY.md` "Recovery after losing the
   server" literally, with only the restore credential and the bucket name, **without the bot token step**
   (do not start a second bot on the same token). Accept: fetch prints the data time, `pg_restore` succeeds,
   `restore_check.sh --exact` → `RESTORE OK`, the step 7 query lists the drill entries with balance 11.35.
   Then delete the temporary instance (and anything attached to it).
6. **Alert path.** Pending Anvar's decision on alerting (Claude builds the alert script after it). Until then,
   only show that the backup container turns **unhealthy** when the off-server copy is too old (for example
   temporarily `OFFSITE_MAX_AGE_HOURS=1` and no upload for over an hour), then restore the setting.

### Gate G1: Anvar reviews the report of Phases 0–5 and approves switching to production.

## Phase 6. Switch to production

1. Change both IAM policies from the drill bucket to the **production** bucket; repeat the Phase 2 access
   table against the production bucket.
2. Delete the drill bucket with all object versions and delete markers.
3. **CONFIRM with Anvar, then** remove the synthetic data: `docker compose down -v` (deletes the database
   volume) and remove the drill dumps and markers from `/srv/nisye-bot/backups`. Only allowed because all data
   is synthetic.
4. Point the root cron line at `s3://<production bucket>/nisye`.

### Gate G2: alerting is in place (script deployed and one test alert received), Rufat's settings decided.

### Gate G3: Rufat's bot token and Telegram id received; Anvar says go.

5. `.env`: Rufat's bot token, `OWNER_TG_IDS` = Rufat's id (plus Anvar's only if Anvar decides so).
   `docker compose up -d --build`. Rufat sends `/start`.
6. `backup.sh once`, `offsite_sync.sh` → `offsite ok` into the production bucket; `offsite_fetch.sh` +
   `restore_check.sh` → `RESTORE OK`.
7. Revoke the test bot in @BotFather.
8. Hand-over to Anvar (and Rufat's password manager): bot token, production bucket name, the
   `nisye-restore` key, owner ids, SSH access details. Report per `DEPLOY.md` §6, no secrets in the report.

## Phase 7. Recurring operations (after go-live)

- Every login: `docker compose ps`, `backup.sh check`.
- Monthly: the off-server restore test (`DEPLOY.md` §4), OS updates and reboot, check cost and credits expiry.
- On any `offsite FAILED`, `DIFFERENT`, `conflict` or broken-`LATEST` message: follow `DEPLOY.md` §4
  "When the upload reports an error"; never delete bucket objects.

## What this costs

Lightsail Small-2GB about $12/month (includes IPv4, disk, traffic); S3 cents per month; the temporary
recovery server in Phase 5 a few cents for an hour. Everything else in this plan is free.

## Not in scope

Managed databases, containers services (ECS/EKS), Lambda, NAT gateways, load balancers, domains/TLS, CI/CD.
Any of these needs a new decision by Anvar.

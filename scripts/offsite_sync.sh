#!/usr/bin/env bash
# Put the newest verified dump into the bucket, with what is needed to restore it later from
# the bucket alone (the server may be gone by then).
#
# Runs on the HOST as root (the dumps are root-owned, mode 600), every hour, for example
# with `sudo crontab -e`:
#
#   17 * * * * AWS_PROFILE=nisye-offsite /srv/nisye-bot/scripts/offsite_sync.sh /srv/nisye-bot/backups s3://<bucket>/nisye >> /var/log/nisye-offsite.log 2>&1
#
# AWS credentials: the profile `nisye-offsite` (override with AWS_PROFILE): s3:PutObject,
# s3:GetObject, s3:ListBucket, no delete. Needs AWS CLI v2 recent enough for conditional
# writes (`aws s3api put-object --if-none-match / --if-match`); an older CLI fails safely.
#
# The bucket is the only judge of what is in it; nothing below decides from a listing or
# from local notes. Every step either succeeds or leaves the bucket as it was:
#   1. the newest good dump named by .last_success must still have the SHA-256 backup.sh
#      recorded after reading it back: a damaged file is never uploaded;
#   2. the dump is written with "only if this key does not exist" (If-None-Match), which S3
#      decides atomically, so a published dump is never replaced, also with two senders.
#      S3 checks the SHA-256 of what arrives. Then it is read back and compared: if the key
#      already held other bytes, that is an error and nothing else is written;
#   3. <name>.sha256 is written: "<dump start, unix time> <name> <bytes> <sha256>";
#   4. LATEST (same format) is read from the bucket and replaced only by a newer dump (a later
#      start second), with "only if it is still what I read" (If-Match): it never moves back,
#      whoever writes it. A wrong record for our own dump is corrected; a newer LATEST is kept
#      only after its dump was checked against it; the same second with another name is a
#      conflict (two sources). So "offsite ok" means a restore through LATEST works;
#   5. .offsite_success locally (same, plus the time of this run), never moved back either.
# `backup.sh check` reads .offsite_success when OFFSITE_MAX_AGE_HOURS is set.
set -uo pipefail
umask 077
export AWS_PROFILE="${AWS_PROFILE:-nisye-offsite}"

usage="usage: offsite_sync.sh <backups dir> <s3://bucket/prefix>"
dir="${1:?$usage}"
dest="${2:?$usage}"
dest="${dest%/}"
case "$dest" in s3://?*) ;; *) echo "$usage" >&2; exit 2 ;; esac
bucket="${dest#s3://}"
prefix=""
case "$bucket" in */*) prefix="${bucket#*/}/"; bucket="${bucket%%/*}" ;; esac

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*"; }
fail() { log "offsite FAILED: $*"; exit 1; }

# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

work=""  # a private temp folder for one run, see run_once

# api OPERATION ARGS...: `aws s3api` on our bucket; its error text is kept in $work/err
api() { aws s3api "$1" --bucket "$bucket" "${@:2}" 2>"$work/err"; }
error_is() { grep -q "($1)" "$work/err"; }
error_text() { tr -s '\n' ' ' < "$work/err"; }

put_text() {  # put_text KEY TEXT [CONDITION...]
  printf '%s\n' "$2" > "$work/text" || return 1
  api put-object --key "$prefix$1" --body "$work/text" "${@:3}" >/dev/null
}

# publish_dump NAME FILE SHA256: afterwards the bucket holds exactly these bytes under NAME
publish_dump() {
  local key="$prefix$1" b64
  b64="$(hex_to_base64 "$3")" || fail "cannot encode the checksum of $1"
  if api put-object --key "$key" --body "$2" --if-none-match '*' --checksum-sha256 "$b64" >/dev/null; then
    log "uploaded $1"
  elif error_is PreconditionFailed; then
    log "$1 is already in the bucket; comparing it with ours"
  else
    fail "upload of $1 failed; the bucket is unchanged: $(error_text)"
  fi
  if ! api get-object --key "$key" "$work/readback" >/dev/null; then
    fail "could not read $1 back from the bucket; nothing recorded: $(error_text)"
  fi
  if [ "$(sha256_of "$work/readback")" != "$3" ]; then
    fail "the bucket holds a DIFFERENT $1 (other bytes than ours). It was not replaced and no record was changed. Look at both files before doing anything."
  fi
}

# latest_target_matches: the dump that LATEST (read into m_*) names is in the bucket with
# exactly the recorded size and SHA-256, i.e. a restore through LATEST would work
latest_target_matches() {
  local name="$m_name" size="$m_size" sum="$m_sum"
  api get-object --key "$prefix$name" "$work/target" >/dev/null \
    || fail "LATEST names $name, which could not be read: $(error_text). LATEST was not changed."
  [ "$(wc -c < "$work/target" | tr -d ' ')" = "$size" ] && [ "$(sha256_of "$work/target")" = "$sum" ]
}

# move_latest EPOCH NAME LINE: afterwards LATEST is LINE, or names a newer dump that was
# checked against its record. Changed only with "if it is still what I read".
move_latest() {
  local try etag
  local -a cond
  for try in 1 2 3 4 5; do
    rm -f -- "$work/latest"
    if etag="$(api get-object --key "${prefix}LATEST" "$work/latest" --query ETag --output text)"; then
      read_marker "$work/latest" \
        || fail "$dest/LATEST is not a valid record; nothing changed. Fix it by hand (DEPLOY.md, section 4)."
      if [ "$m_epoch $m_name $m_size $m_sum" = "$3" ]; then
        log "LATEST already points to $2"; return 0
      elif [ "$m_name" = "$2" ]; then
        # Our dump, with a record that does not describe it (as M1.5 could leave it).
        # Our bytes were just compared with the bucket's, so ours is the true record.
        log "LATEST names $2 with a wrong record; correcting it"
        cond=(--if-match "$etag")
      elif [ "$m_epoch" -gt "$1" ]; then
        if latest_target_matches; then
          log "LATEST stays at the newer $m_name (checked)"; return 0
        fi
        fail "LATEST names the newer $m_name, but that file does not match the size and SHA-256 in LATEST: a restore through LATEST would fail. LATEST was not changed; see DEPLOY.md, section 4."
      elif [ "$m_epoch" -eq "$1" ]; then
        fail "conflict: LATEST names $m_name, which started in the same second as $2. Two sources seem to upload to this bucket, and their order is unknown. LATEST was not changed; see DEPLOY.md, section 4."
      else
        cond=(--if-match "$etag")
      fi
    elif error_is NoSuchKey; then
      cond=(--if-none-match '*')
    else
      fail "could not read $dest/LATEST; it was not changed: $(error_text)"
    fi
    if put_text LATEST "$3" "${cond[@]}"; then
      log "LATEST now points to $2"; return 0
    fi
    if ! error_is PreconditionFailed && ! error_is ConditionalRequestConflict && ! error_is NoSuchKey; then
      fail "could not update $dest/LATEST: $(error_text)"
    fi
    log "LATEST changed while we wrote it (attempt $try); reading it again"
  done
  fail "LATEST kept changing; it was left as it is. The next run will try again."
}

sync_newest() {
  read_marker "$dir/.last_success" || fail "no valid $dir/.last_success: run a backup first"
  local epoch="$m_epoch" name="$m_name" size="$m_size" sum="$m_sum" line
  [ -f "$dir/$name" ] || fail "$dir/$name (newest good dump) is missing"
  if [ "$(sha256_of "$dir/$name")" != "$sum" ]; then
    fail "$dir/$name has changed since it was verified (checksum differs); not uploading it"
  fi
  line="$epoch $name $size $sum"

  publish_dump "$name" "$dir/$name" "$sum"
  put_text "$name.sha256" "$line" || fail "$name is in the bucket, but $name.sha256 could not be written: $(error_text)"
  move_latest "$epoch" "$name" "$line"

  if read_marker "$dir/.offsite_success" && [ "$m_epoch" -gt "$epoch" ]; then
    log "offsite ok: $name is in the bucket ($dir/.offsite_success already names the newer $m_name)"
    return 0
  fi
  write_atomically "$dir/.offsite_success" "$line $(date -u +%s)" \
    || fail "uploaded, but could not write $dir/.offsite_success"
  log "offsite ok: $name ($size bytes, SHA-256 checked) is at $dest"
}

run_once() {  # fail() exits the subshell only, so the temp folder is always removed
  local rc=0
  work="$(mktemp -d "$dir/.tmp.XXXXXX")" || fail "cannot create a temp folder in $dir"
  ( sync_newest ) || rc=$?
  rm -rf -- "$work"
  return "$rc"
}

with_lock "$dir/.offsite.lock" "offsite upload" run_once || exit 1

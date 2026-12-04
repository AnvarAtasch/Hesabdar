#!/usr/bin/env bash
# Daily logical backup of the ledger. Runs inside the `backup` container (postgres image).
#
#   backup.sh          loop forever: back up, then sleep a day (retry in an hour on failure)
#   backup.sh once     one backup; exit 0 = ok, 2 = schema not migrated yet, other = FAILED
#   backup.sh check    healthcheck: exit 0 only if the dump named by the success marker is
#                      still there, unchanged, and younger than MAX_AGE_HOURS (and, when
#                      OFFSITE_MAX_AGE_HOURS > 0, a verified off-server copy is young enough)
#
# A backup counts only if pg_dump succeeded, the WHOLE archive reads back with pg_restore,
# and the file was moved into place. Only then is the success marker written and old files
# pruned; the newest KEEP_MIN are always kept, so failures can never age out the last good one.
#
# Only one backup runs at a time (the loop and a manual `once` can overlap): a second one
# waits for the first, up to LOCK_WAIT_SECONDS, then fails without publishing. So the newest
# snapshot is always published last and named by the marker, and no dump overwrites another.
#
# The marker .last_success is one line: "<dump start, unix time> <file name> <bytes> <sha256>".
# The checksum is taken from the archive right after it was read back completely. `check`
# vouches for that one file only (older dumps never make it pass) and recomputes the checksum.
# .offsite_success (written by offsite_sync.sh on the host) has the same first four fields.
#
# Every step is checked explicitly. Do not rely on `set -e`: bash ignores it inside a function
# called as `backup_once || ...`, which is exactly how the loop calls it.
# Connection comes from the usual PG* environment variables.
set -uo pipefail
umask 077  # dumps hold names, phones and amounts: owner-only files

BACKUP_DIR="${BACKUP_DIR:-/backups}"
KEEP_DAYS="${KEEP_DAYS:-30}"
KEEP_MIN="${KEEP_MIN:-7}"
INTERVAL_SECONDS="${INTERVAL_SECONDS:-86400}"
RETRY_SECONDS="${RETRY_SECONDS:-3600}"
MAX_AGE_HOURS="${MAX_AGE_HOURS:-26}"
LOOP_ITERATIONS="${LOOP_ITERATIONS:-0}"  # 0 = forever (tests use 1)
OFFSITE_MAX_AGE_HOURS="${OFFSITE_MAX_AGE_HOURS:-0}"  # 0 = off-server copy not monitored
LOCK_WAIT_SECONDS="${LOCK_WAIT_SECONDS:-900}"
export BACKUP_LOCK="${BACKUP_LOCK:-auto}"  # auto = flock if installed (it is in the postgres image)

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*"; }
fail() { log "backup FAILED: $*"; return 1; }

# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

locked_backup() {
  mkdir -p "$BACKUP_DIR" || { fail "cannot create $BACKUP_DIR"; return 1; }
  with_lock "$BACKUP_DIR/.backup.lock" backup backup_once
}

prune() {
  local i=0 f keep=""
  if read_marker "$BACKUP_DIR/.last_success"; then keep="$BACKUP_DIR/$m_name"; fi
  while IFS= read -r f; do
    i=$((i + 1))
    if [ "$i" -le "$KEEP_MIN" ] || [ "$f" = "$keep" ]; then continue; fi
    if [ -n "$(find "$f" -maxdepth 0 -mtime +"$KEEP_DAYS")" ]; then
      if rm -f -- "$f"; then log "pruned $f"; else log "could not prune $f"; fi
    fi
  done < <(ls -1t "$BACKUP_DIR"/nisye-*.dump 2>/dev/null)
  # temp files (and offsite_sync temp folders) left by a crash, or a forgotten restore-test download
  find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 \( -name '.nisye-*' -o -name '.offsite-check.*' -o -name '.tmp.*' \) \
    -mtime +1 -exec rm -rf -- {} + 2>/dev/null
  return 0
}

backup_once() {
  local migrated
  if ! migrated="$(psql -XqAt -v ON_ERROR_STOP=1 \
        -c "select to_regclass('public.alembic_version') is not null" 2>&1)"; then
    fail "cannot query the database: $migrated"; return 1
  fi
  if [ "$migrated" != "t" ]; then
    log "backup skipped: schema not migrated yet (the app has not started once)"
    return 2
  fi

  local started stamp tmp out size sum previous="" waited=0
  # The start second orders dumps (LATEST in the bucket follows it), so each dump of this
  # folder starts in a later second than the one before; runs never overlap (backup lock).
  # pg_dump's snapshot is taken after this time: the data is at least this new.
  read_marker "$BACKUP_DIR/.last_success" && previous="$m_epoch"
  started="$(date -u +%s)"
  while [ -n "$previous" ] && [ "$started" -le "$previous" ] && [ "$waited" -lt 15 ]; do
    sleep 0.2; waited=$((waited + 1)); started="$(date -u +%s)"
  done
  if [ -n "$previous" ] && [ "$started" -le "$previous" ]; then
    log "WARNING: the clock ($started) is not past the previous dump's start ($previous); this dump will not count as newer"
  fi
  stamp="$(utc_time "$started" %Y-%m-%dT%H%M%SZ)" || { fail "cannot format the time $started"; return 1; }
  if ! tmp="$(mktemp "$BACKUP_DIR/.nisye-$stamp.XXXXXX")"; then
    fail "cannot create a temp file in $BACKUP_DIR"; return 1
  fi

  if ! pg_dump --format=custom --no-owner --file="$tmp"; then
    rm -f -- "$tmp"; fail "pg_dump exited with an error"; return 1
  fi
  # Read the ENTIRE archive (every data block), not just its table of contents.
  if ! pg_restore --file=/dev/null "$tmp"; then
    rm -f -- "$tmp"; fail "archive does not read back completely"; return 1
  fi
  if ! pg_restore --list "$tmp" 2>/dev/null | grep -q "TABLE DATA public entries"; then
    rm -f -- "$tmp"; fail "archive has no ledger data"; return 1
  fi
  # The checksum of exactly the bytes that were just read back.
  if ! sum="$(sha256_of "$tmp")" || [ "${#sum}" -ne 64 ]; then
    rm -f -- "$tmp"; fail "cannot compute the checksum"; return 1
  fi

  out="$BACKUP_DIR/nisye-$stamp.dump"
  if [ -e "$out" ]; then out="$BACKUP_DIR/nisye-$stamp-$$.dump"; fi
  if ! mv -- "$tmp" "$out" || [ ! -s "$out" ]; then
    rm -f -- "$tmp"; fail "could not publish $out"; return 1
  fi
  if ! size="$(wc -c < "$out" | tr -d ' ')" || [ -z "$size" ] \
     || ! write_atomically "$BACKUP_DIR/.last_success" "$started $(basename "$out") $size $sum"; then
    fail "dump $out written but the success marker could not be updated"; return 1
  fi
  log "backup ok: $out ($size bytes)"
  prune
  return 0
}

check() {
  local now age file actual msg
  now="$(date -u +%s)"
  case "$MAX_AGE_HOURS$OFFSITE_MAX_AGE_HOURS" in *[!0-9]*)
    echo "MAX_AGE_HOURS and OFFSITE_MAX_AGE_HOURS must be whole numbers"; return 1 ;;
  esac
  if ! read_marker "$BACKUP_DIR/.last_success"; then
    echo "no good backup recorded (success marker missing or from an older version)"
    return 1
  fi
  age=$(( now - m_epoch ))
  if [ "$age" -gt $(( MAX_AGE_HOURS * 3600 )) ]; then
    echo "no good backup in the last ${MAX_AGE_HOURS}h (last: $m_name)"
    return 1
  fi
  file="$BACKUP_DIR/$m_name"
  if [ ! -f "$file" ]; then
    echo "last good backup $m_name is missing"
    return 1
  fi
  actual="$(wc -c < "$file" | tr -d ' ')"
  if [ "$actual" != "$m_size" ]; then
    echo "last good backup $m_name has changed: $actual bytes, expected $m_size"
    return 1
  fi
  if [ "$(sha256_of "$file")" != "$m_sum" ]; then
    echo "last good backup $m_name has changed: its checksum no longer matches"
    return 1
  fi
  msg="last good backup $(( age / 60 )) min ago: $m_name"
  if [ "$OFFSITE_MAX_AGE_HOURS" -gt 0 ]; then
    if ! read_marker "$BACKUP_DIR/.offsite_success"; then
      echo "$msg; but no verified off-server copy"
      return 1
    fi
    age=$(( now - m_epoch ))
    if [ "$age" -gt $(( OFFSITE_MAX_AGE_HOURS * 3600 )) ]; then
      echo "$msg; but the newest off-server copy ($m_name) holds data $(( age / 3600 ))h old, limit ${OFFSITE_MAX_AGE_HOURS}h"
      return 1
    fi
    msg="$msg; off-server copy $(( age / 60 )) min old: $m_name"
  fi
  echo "$msg"
}

loop() {
  local n=0 rc
  while true; do
    rc=0
    locked_backup || rc=$?
    n=$((n + 1))
    if [ "$LOOP_ITERATIONS" -gt 0 ] && [ "$n" -ge "$LOOP_ITERATIONS" ]; then return "$rc"; fi
    case "$rc" in
      0) sleep "$INTERVAL_SECONDS" ;;
      2) sleep 300 ;;  # waiting for the app's first migration
      *) log "will retry in ${RETRY_SECONDS}s"; sleep "$RETRY_SECONDS" ;;
    esac
  done
}

case "${1:-loop}" in
  once) locked_backup; exit $? ;;
  check) check; exit $? ;;
  loop) loop; exit $? ;;
  *) echo "usage: backup.sh [loop|once|check]" >&2; exit 64 ;;
esac

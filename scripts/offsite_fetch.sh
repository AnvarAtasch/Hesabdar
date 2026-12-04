#!/usr/bin/env bash
# Get a verified dump back from the bucket, using nothing but the bucket: the same command
# serves the monthly restore test and recovery on a new, empty server.
#
#   sudo env AWS_PROFILE=nisye-restore scripts/offsite_fetch.sh <backups dir> s3://<bucket>/nisye [<dump name>]
#
# Without a name it reads LATEST (the newest confirmed dump); with a name, <name>.sha256 (an
# older restore point). Both hold "<dump start> <name> <bytes> <sha256>", written by
# offsite_sync.sh. It downloads the dump into a NEW private temp file in <backups dir>
# (created if missing), checks its SHA-256 against that record, and prints the file's path.
#
# AWS credentials: the read-only profile `nisye-restore` (s3:GetObject only; no listing is
# needed), kept apart from the upload profile. On any failure it prints no path, leaves no
# file behind and exits non-zero, so `f=$(...) && restore ...` never touches a wrong file.
set -uo pipefail
umask 077
export AWS_PROFILE="${AWS_PROFILE:-nisye-restore}"

usage="usage: offsite_fetch.sh <backups dir> <s3://bucket/prefix> [<dump name>]"
dir="${1:?$usage}"
dest="${2:?$usage}"
want="${3:-}"
dest="${dest%/}"

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*" >&2; }  # stdout carries only the path
record="" tmp=""
cleanup() { [ -n "$record" ] && rm -f -- "$record"; [ -n "$tmp" ] && rm -f -- "$tmp"; }
fail() { cleanup; log "fetch FAILED: $*"; exit 1; }
trap 'cleanup; exit 1' INT TERM

# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

if [ -n "$want" ]; then
  valid_dump_name "$want" || fail "not a dump name: $want"
  key="$want.sha256"
else
  key="LATEST"
fi

mkdir -p "$dir" || fail "cannot create $dir"
record="$(mktemp "$dir/.offsite-check.XXXXXX")" || { record=""; fail "cannot create a temp file in $dir"; }
if ! aws s3 cp "$dest/$key" "$record" --only-show-errors >&2; then
  fail "could not read $dest/$key (does profile $AWS_PROFILE have s3:GetObject?)"
fi
read_marker "$record" || fail "$dest/$key is not a valid record"
if [ -n "$want" ] && [ "$m_name" != "$want" ]; then
  fail "$dest/$key describes $m_name, not $want"
fi
rm -f -- "$record"
record=""

tmp="$(mktemp "$dir/.offsite-check.XXXXXX")" || { tmp=""; fail "cannot create a temp file in $dir"; }
if ! aws s3 cp "$dest/$m_name" "$tmp" --only-show-errors >&2; then
  fail "could not download $dest/$m_name"
fi
if [ "$(sha256_of "$tmp")" != "$m_sum" ]; then
  fail "$dest/$m_name is not the dump that was verified (checksum differs)"
fi
when="$(utc_time "$m_epoch" %Y-%m-%dT%H:%M:%SZ || echo "unix time $m_epoch")"
# The time is when the backup started; the snapshot was taken a moment later. So it is a
# lower bound: all entries before it are in the dump, entries after it may already be too.
log "fetched $m_name, checksum matches. It holds everything recorded before $when (UTC);" \
    "entries from that second on may or may not be in it: check each one against the restored" \
    "data before entering it again (DEPLOY.md, recovery step 7)"
echo "$tmp"

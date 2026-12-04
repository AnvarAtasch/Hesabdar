#!/usr/bin/env bash
# Restore a dump into a throwaway database, prove it is complete, then drop it.
# Run inside the postgres container (see DEPLOY.md):
#
#   docker compose exec postgres bash /scripts/restore_check.sh /backups/nisye-XXXX.dump [--exact]
#
# Fails on ANY restore error (no half-restored database counts as success).
# --exact: the restored fingerprint (rows, sequences, table and column definitions, guards
# and whether they are switched on) must equal the live database's. Use it right after a
# fresh backup, or with the app stopped.
set -euo pipefail

dump="${1:?usage: restore_check.sh <dump file> [--exact]}"
mode="${2:-}"
export PGUSER="${PGUSER:-${POSTGRES_USER:-nisye}}"
live_db="${PGDATABASE:-${POSTGRES_DB:-nisye}}"
scratch="restore_check_$$"
here="$(cd "$(dirname "$0")" && pwd)"

if [ ! -s "$dump" ]; then
  echo "RESTORE FAILED: $dump is missing or empty"
  exit 1
fi

psql -Xq -v ON_ERROR_STOP=1 -d postgres -c "CREATE DATABASE $scratch"
trap 'psql -Xq -d postgres -c "DROP DATABASE IF EXISTS $scratch" >/dev/null 2>&1 || true' EXIT

if ! pg_restore --exit-on-error --single-transaction --no-owner --no-acl -d "$scratch" "$dump"; then
  echo "RESTORE FAILED: pg_restore reported an error"
  exit 1
fi

fp() { psql -XqAt -v ON_ERROR_STOP=1 -F ' = ' -d "$1" -f "$here/fingerprint.sql"; }
restored="$(fp "$scratch")"
echo "--- restored copy"
echo "$restored"

# The append-only guards must exist AND be switched on in the copy.
triggers="$(sed -n 's/^ledger_triggers = //p' <<<"$restored")"
for guard in entries_no_update_delete entries_no_truncate; do
  case ",$triggers," in
    *",$guard=on,"*) ;;
    *) echo "RESTORE FAILED: append-only guard $guard is missing or switched off"; exit 1 ;;
  esac
done
if ! grep -qx 'entries_next_id_ok = yes' <<<"$restored"; then
  echo "RESTORE FAILED: id sequence is behind the data"
  exit 1
fi
# The append-only guard must still bite in the copy.
if psql -Xq -d "$scratch" -c "TRUNCATE entries" >/dev/null 2>&1; then
  echo "RESTORE FAILED: entries can be truncated in the restored copy"
  exit 1
fi

if [ "$mode" = "--exact" ]; then
  live="$(fp "$live_db")"
  if [ "$live" != "$restored" ]; then
    echo "--- live database"
    echo "$live"
    echo "RESTORE FAILED: restored copy differs from the live database"
    exit 1
  fi
  echo "(matches the live database exactly)"
fi
echo "RESTORE OK"

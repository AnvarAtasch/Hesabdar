#!/usr/bin/env bash
# Creates the app and backup database roles (see roles.psql). The postgres image runs this
# once, when the database volume is first created. On an existing volume run it by hand:
#   docker compose exec postgres bash /docker-entrypoint-initdb.d/10-roles.sh
# Written to work both executed and sourced (the image may do either): no `set -e`, no exit.
if psql -Xq -v ON_ERROR_STOP=1 --username "${POSTGRES_USER:?}" --dbname "${POSTGRES_DB:?}" \
    -v app_pw="${APP_DB_PASSWORD:?APP_DB_PASSWORD is not set}" \
    -v backup_pw="${BACKUP_DB_PASSWORD:?BACKUP_DB_PASSWORD is not set}" \
    -v owner="$POSTGRES_USER" -v dbname="$POSTGRES_DB" \
    -f "${ROLES_SQL:-/docker-entrypoint-initdb.d/roles.psql}"; then
  echo "database roles nisye_app and nisye_backup are ready"
else
  echo "creating database roles FAILED" >&2
  false
fi

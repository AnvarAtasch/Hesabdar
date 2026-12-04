# Shared helpers for backup.sh, offsite_sync.sh and offsite_fetch.sh. Sourced, never run.
# Each caller defines log().

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum -- "$1" | cut -d' ' -f1
  else shasum -a 256 -- "$1" | cut -d' ' -f1; fi
}

# hex_to_base64 HEX: the bytes a hex string stands for, base64-encoded (S3's checksum format)
hex_to_base64() {
  case "$1" in ''|*[!0-9a-f]*) return 1 ;; esac
  [ $(( ${#1} % 2 )) -eq 0 ] || return 1
  # shellcheck disable=SC2059  # the format IS the data: \xHH escapes
  printf "$(printf '%s' "$1" | sed 's/../\\x&/g')" | base64 | tr -d '\n'
}

# utc_time EPOCH FORMAT: that unix time in UTC (GNU date, then BSD date)
utc_time() {
  date -u -d "@$1" "+$2" 2>/dev/null || date -u -r "$1" "+$2" 2>/dev/null
}

# valid_dump_name NAME: a published dump name, nothing that could leave the folder
valid_dump_name() {
  case "$1" in nisye-*.dump) ;; *) return 1 ;; esac
  case "$1" in *[!A-Za-z0-9._-]*) return 1 ;; esac
  return 0
}

# read_marker FILE: reads "<dump start, unix time> <name> <bytes> <sha256> ..." into
# m_epoch, m_name, m_size, m_sum; returns 1 if the file is missing or malformed.
# Used for .last_success, .offsite_success, and LATEST / <name>.sha256 in the bucket.
read_marker() {
  m_epoch="" m_name="" m_size="" m_sum=""
  [ -f "$1" ] || return 1
  read -r m_epoch m_name m_size m_sum _ < "$1" || true
  case "$m_epoch" in ''|*[!0-9]*) return 1 ;; esac
  case "$m_size" in ''|*[!0-9]*) return 1 ;; esac
  valid_dump_name "$m_name" || return 1
  [ "${#m_sum}" -eq 64 ] || return 1
  case "$m_sum" in *[!0-9a-f]*) return 1 ;; esac
  return 0
}

# write_atomically FILE TEXT: FILE is replaced in one step, never seen half written.
# The temp name is unique, so two writers never share it.
write_atomically() {
  local tmp
  tmp="$(mktemp "$(dirname "$1")/.tmp.XXXXXX")" || return 1
  if ! printf '%s\n' "$2" > "$tmp" || ! mv -f -- "$tmp" "$1"; then
    rm -f -- "$tmp"
    return 1
  fi
}

pid_alive() {
  kill -0 "$1" 2>/dev/null && return 0
  # kill -0 also fails for a live process of another user; ask ps when it is there
  if command -v ps >/dev/null 2>&1; then ps -p "$1" >/dev/null 2>&1; return $?; fi
  return 0  # cannot tell: assume alive, never steal
}

# with_lock LOCK WHAT CMD...: run CMD while no other run holds LOCK; waits up to
# LOCK_WAIT_SECONDS, then logs "WHAT FAILED: another WHAT is still running" and returns 1
# without running CMD.
#   flock (util-linux, in the postgres image and on Linux servers): the kernel drops the lock
#     when the process ends, however it ends.
#   elsewhere (BACKUP_LOCK=mkdir, or no flock, e.g. a Mac running the tests): the lock is a
#     symlink LOCK.pid whose target is the holder's pid. It appears and disappears in one step
#     (no empty, unowned state). A link to a pid that no longer runs is taken over.
with_lock() {
  local lock="$1" what="$2" rc=0
  shift 2
  local mode="${BACKUP_LOCK:-auto}" wait="${LOCK_WAIT_SECONDS:-900}"
  if [ "$mode" = auto ]; then
    if command -v flock >/dev/null 2>&1; then mode=flock; else mode=link; fi
  fi
  if [ "$mode" = flock ]; then
    {
      if ! flock -w "$wait" 9; then
        log "$what FAILED: another $what is still running after ${wait}s; nothing published"
        return 1
      fi
      "$@" || rc=$?
      return "$rc"
    } 9>>"$lock"
  fi

  local link="$lock.pid" waited=0 holder
  if [ -d "$link" ] && [ ! -L "$link" ]; then
    log "$link is a folder, not a lock; remove it"
    return 1
  fi
  while ! ln -s "$$" "$link" 2>/dev/null; do
    holder="$(readlink "$link" 2>/dev/null || true)"
    if [ -n "$holder" ] && { [ "$holder" = "$$" ] || ! pid_alive "$holder"; }; then
      # left by a process that ended without releasing it: remove it if it is still that one
      if [ "$(readlink "$link" 2>/dev/null || true)" = "$holder" ]; then rm -f -- "$link"; fi
      continue
    fi
    if [ "$waited" -ge "$wait" ]; then
      log "$what FAILED: another $what is still running after ${wait}s (process ${holder:-?}); nothing published." \
          "If none is running, delete $link"
      return 1
    fi
    sleep 1
    waited=$((waited + 1))
  done
  # shellcheck disable=SC2064  # expand now: release exactly our own link
  trap "[ \"\$(readlink '$link' 2>/dev/null)\" = '$$' ] && rm -f -- '$link'" EXIT
  "$@" || rc=$?
  if [ "$(readlink "$link" 2>/dev/null || true)" = "$$" ]; then rm -f -- "$link"; fi
  trap - EXIT
  return "$rc"
}

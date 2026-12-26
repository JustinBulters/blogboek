#!/bin/sh
# Starts as root only to make the data folder writable. The app itself always runs as PUID:PGID.
set -eu

fail() { echo "blogboek: $1" >&2; exit 1; }

case "${PUID:-}" in ''|*[!0-9]*|0) fail "set PUID in .env to a user id on the NAS (not 0)";; esac
case "${PGID:-}" in ''|*[!0-9]*) fail "set PGID in .env to a group id on the NAS";; esac

as_app="setpriv --reuid=$PUID --regid=$PGID --clear-groups --no-new-privs"

find /data ! -user "$PUID" -exec chown "$PUID:$PGID" {} + 2>/dev/null || true
$as_app sh -c 'umask 077; touch /data/.write-test && rm /data/.write-test' 2>/dev/null \
  || fail "user $PUID:$PGID cannot write to the data folder; check PUID and PGID in .env and the folder permissions on the NAS"

umask 077
exec $as_app "$@"

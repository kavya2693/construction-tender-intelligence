#!/usr/bin/env bash
# Project-local PostgreSQL for development and tests (no Docker needed).
# Usage: scripts/local-db.sh start|stop|status
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATA="$ROOT/var/pgdata"
PORT="${PGPORT_LOCAL:-5433}"
case "${1:-status}" in
  start)
    if [ ! -d "$DATA" ]; then
      mkdir -p "$ROOT/var"
      initdb -D "$DATA" -U tender --auth=trust >/dev/null
    fi
    if pg_ctl -D "$DATA" status >/dev/null 2>&1; then echo "already running"; exit 0; fi
    if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then echo "port $PORT is in use" >&2; exit 1; fi
    pg_ctl -D "$DATA" -l "$ROOT/var/postgres.log" -o "-p $PORT -k /tmp -c listen_addresses=127.0.0.1" -w start >/dev/null
    psql -h 127.0.0.1 -p "$PORT" -U tender -d postgres -tc "SELECT 1 FROM pg_database WHERE datname='tender_intelligence'" | grep -q 1 \
      || createdb -h 127.0.0.1 -p "$PORT" -U tender tender_intelligence
    echo "postgres running on 127.0.0.1:$PORT"
    ;;
  stop) pg_ctl -D "$DATA" -m fast stop ;;
  status) pg_ctl -D "$DATA" status || true ;;
  *) echo "usage: $0 start|stop|status" >&2; exit 2 ;;
esac

#!/usr/bin/env bash
set -uo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$HERE/batch.env"
: "${DEADLINE_EPOCH:?}"
WAVE=$1
NAME=$2
mkdir -p "$WORK/logs"
printf 'started %s\n' "$(date -u +%FT%TZ)" >> "$WORK/logs/$NAME.log"
cd "$ROOT"
flock --close -w 600 "$WORK/.gpu.lock" "$PY" scripts/supervise_route_experiments.py "$WAVE" \
  --locked --deadline-epoch "$DEADLINE_EPOCH" >> "$WORK/logs/$NAME.log" 2>&1
code=$?
printf 'finished %s exit=%s\n' "$(date -u +%FT%TZ)" "$code" >> "$WORK/logs/$NAME.log"
printf '%s\n' "$code" > "$WORK/logs/$NAME.status"
exit $code

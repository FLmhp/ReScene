#!/bin/bash
set -u
WORK=/root/autodl-tmp/dual-route-20261129T044651Z-59741a279fe0
ROOT=$WORK/root
HOST_DATA=/root/autodl-tmp/rescene-mv4090/rescene
LOCK=/root/autodl-tmp/rescene-mv4090/.gpu.lock
export RESCENE_ROOT="$ROOT" RESCENE_EXPERIMENT_SOURCE="$ROOT" RESCENE_DATA_ROOT="$HOST_DATA"
export RESCENE_DELIVERY_ROOT="$WORK" RESCENE_ARCHIVE_LOCAL=1 RESCENE_EXPERIMENT_ARCHIVE="$WORK/archive"
export PYTHONPATH="$ROOT/src"
export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}:/root/autodl-tmp/rescene-mv4090/system-libs/usr/lib/x86_64-linux-gnu"
cd "$ROOT"
echo "START $(date -u +%Y-%m-%dT%H:%M:%SZ) epoch=$(date +%s) deadline=1796036910"
exec flock --close -w 60 "$LOCK" "$ROOT/.venv/bin/python" -u scripts/supervise_route_experiments.py "$WORK/plans/screen/wave-01.json" --locked --deadline-epoch 1796036910

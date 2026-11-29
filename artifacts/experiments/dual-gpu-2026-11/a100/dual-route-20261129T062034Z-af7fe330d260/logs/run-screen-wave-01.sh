#!/bin/bash
set -u
W=/home/loch/rescene-data/dual-route-20261129T062034Z-af7fe330d260
R=/home/loch/ReScene
export RESCENE_ROOT="$W/root" RESCENE_EXPERIMENT_SOURCE="$W/root" RESCENE_DATA_ROOT=/home/loch/rescene-data
export RESCENE_DELIVERY_ROOT="$W" RESCENE_ARCHIVE_LOCAL=1 RESCENE_EXPERIMENT_ARCHIVE="$W/archive"
export PYTHONPATH="$W/root/src"
export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}:$R/.venv/lib/python3.11/site-packages/nvidia/cuda_runtime/lib:$R/.venv/lib/python3.11/site-packages/nvidia/curand/lib"
cd "$W/root"
echo "START $(date -u +%Y-%m-%dT%H:%M:%SZ) epoch=$(date +%s) deadline=1796041234"
flock --close -w 120 "$R/.gpu.lock" "$W/root/.venv/bin/python" -u scripts/supervise_route_experiments.py "$W/plans/screen/wave-01.json" --locked --deadline-epoch 1796041234
echo "EXIT $? $(date -u +%Y-%m-%dT%H:%M:%SZ)"

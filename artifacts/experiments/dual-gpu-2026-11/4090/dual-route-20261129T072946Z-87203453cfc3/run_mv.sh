#!/usr/bin/env bash
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$HERE/batch.env"
SEED=${1:?seed}
BASE=$WORK/runs/golden-kitchen-12-fast-vggt-v1-base-s${SEED}-7000
LIST=$WORK/mv/golden-s${SEED}-images.json
NPZ=$WORK/mv/golden-s${SEED}.npz
OUT100=$WORK/runs/golden-kitchen-12-mv-filtered-s${SEED}-100
OUT7000=$WORK/runs/golden-kitchen-12-mv-filtered-s${SEED}-7000
mkdir -p "$WORK/mv"
sha256sum /root/autodl-tmp/rescene-mv4090/models/MVDp_s2.pth
cd "$ROOT"
"$PY" scripts/mvdust3r_experiment.py --image-list "$LIST" --vggt-run "$BASE" --views 12
/root/autodl-tmp/rescene-mv4090/env/bin/python scripts/mvdust3r_infer.py \
  --scene-dir "$BASE" --image-list "$LIST" \
  --weights /root/autodl-tmp/rescene-mv4090/models/MVDp_s2.pth \
  --repo /root/autodl-tmp/rescene-mv4090/upstream \
  --output "$NPZ" --views 12 --seed 42 --device cuda
"$PY" scripts/mvdust3r_experiment.py --mv --vggt-run "$BASE" --npz "$NPZ" \
  --output "$OUT100" --views 12 --steps 100 --seed 42
"$PY" scripts/mvdust3r_experiment.py --mv --vggt-run "$BASE" --npz "$NPZ" \
  --output "$OUT7000" --views 12 --steps 7000 --seed 42
"$PY" scripts/mvdust3r_experiment.py --report --vggt-run "$BASE" --output "$OUT7000" --steps 7000

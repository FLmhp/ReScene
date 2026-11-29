#!/usr/bin/env bash
set -uo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
code=0
for seed in 42 43 44; do
  echo "=== seed $seed ==="
  if ! bash "$HERE/run_mv.sh" "$seed"; then
    echo "seed $seed failed; leaving its 7000 run unmade"
    code=1
  fi
done
exit $code

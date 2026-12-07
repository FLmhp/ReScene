"""Sample GPU memory while several reconstruction jobs run, and print the stage timeline.

The probe reads job stages through the public API and samples ``nvidia-smi`` over SSH at a fixed
interval, so a parallel-acceptance run leaves two artefacts: ``gpu.csv`` (one row per sample) and a
timeline of stage windows parsed from the job API.

Both endpoints need credentials, which are read from the environment and never written to disk::

    export RESCENE_API_TOKEN=...           # admin or project member token
    python scripts/acceptance/parallel_probe.py \
        --project-id <uuid> --job <uuid> --job <uuid> --ssh <host> --out evidence/parallel
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path

API = "https://api.rescene.xyz"
GPU_QUERY = "nvidia-smi --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits"


def request(path: str, token: str) -> object:
    """GET one API path and decode its JSON body."""
    req = urllib.request.Request(f"{API}{path}", headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=30) as response:  # noqa: S310 - fixed API host
        return json.loads(response.read())


def gpu_memory(ssh_host: str | None) -> tuple[int | None, int | None]:
    """Return (used MiB, utilisation %) for the sampled GPU, or (None, None) locally."""
    command: Sequence[str] = ["ssh", "-o", "BatchMode=yes", ssh_host, GPU_QUERY] if ssh_host else GPU_QUERY.split()
    result = subprocess.run(list(command), capture_output=True, text=True, timeout=30, check=False)
    if result.returncode != 0:
        return None, None
    used, utilisation = (part.strip() for part in result.stdout.strip().splitlines()[0].split(",")[:2])
    return int(float(used)), int(float(utilisation))


def stages(job_id: str, token: str) -> list[dict[str, object]]:
    """Return the stage rows of one job."""
    payload = request(f"/v1/jobs/{job_id}/stages", token)
    return payload if isinstance(payload, list) else []


def job_status(job_id: str, token: str) -> str:
    """Return the job status string."""
    payload = request(f"/v1/jobs/{job_id}", token)
    return str(payload.get("status", "")) if isinstance(payload, dict) else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--job", action="append", required=True, help="job id to watch (repeatable)")
    parser.add_argument("--out", type=Path, required=True, help="directory for gpu.csv and timeline.json")
    parser.add_argument("--ssh", default=None, help="host to sample nvidia-smi on; omit for the local GPU")
    parser.add_argument("--interval", type=float, default=0.5, help="sampling interval in seconds")
    parser.add_argument("--timeout", type=float, default=3600.0, help="stop after this many seconds")
    parser.add_argument("--token-env", default="RESCENE_API_TOKEN", help="name of the variable holding the token")
    parser.add_argument("--project-id", default=None, help="project the jobs belong to (recorded in the timeline)")
    args = parser.parse_args(argv)

    import os

    token = os.environ.get(args.token_env, "")
    if not token:
        print(f"missing token in {args.token_env}", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + args.timeout
    rows: list[tuple[str, int | None, int | None, dict[str, str]]] = []
    while time.monotonic() < deadline:
        used, utilisation = gpu_memory(args.ssh)
        statuses = {job: job_status(job, token) for job in args.job}
        rows.append((dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), used, utilisation, statuses))
        running = sum(1 for status in statuses.values() if status == "RUNNING")
        print(f"{rows[-1][0]} gpu={used}MiB util={utilisation}% running={running} {statuses}", flush=True)
        if all(status in {"SUCCEEDED", "FAILED", "CANCELLED"} for status in statuses.values()):
            break
        time.sleep(args.interval)

    with (args.out / "gpu.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["timestamp", "used_mib", "utilization_pct", *args.job])
        for stamp, used, utilisation, statuses in rows:
            writer.writerow([stamp, used, utilisation, *(statuses[job] for job in args.job)])

    timeline = {
        "project_id": args.project_id,
        "jobs": args.job,
        "peak_used_mib": max((row[1] or 0) for row in rows),
        "samples": len(rows),
        "stages": {job: stages(job, token) for job in args.job},
    }
    (args.out / "timeline.json").write_text(json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"peak {timeline['peak_used_mib']} MiB over {len(rows)} samples; wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

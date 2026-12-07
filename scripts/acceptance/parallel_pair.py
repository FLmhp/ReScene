"""Run two FAST jobs at once and sample the 5090 while they overlap.

Submits half the ready assets to each job, samples ``nvidia-smi`` over SSH every few
seconds, and writes ``jobs.json`` plus a GPU CSV. This is the evidence behind the
2 task slots / 2 GPU stage slots / 28000 MiB deployment default.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import time
import urllib.request

API = "https://api.rescene.xyz"
GPU_QUERY = "nvidia-smi --query-gpu=memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits"


def request(method: str, path: str, token: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{API}{path}", data=data, method=method)
    req.add_header("authorization", f"Bearer {token}")
    if data:
        req.add_header("content-type", "application/json")
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                return json.loads(response.read() or b"{}")
        except Exception:
            if attempt == 3:
                raise
            time.sleep(3)
    raise RuntimeError("unreachable")


def gpu(ssh_host: str) -> tuple[int | None, int | None, int | None]:
    command = ["ssh", "-o", "BatchMode=yes", ssh_host, GPU_QUERY]
    result = subprocess.run(command, capture_output=True, text=True, timeout=45, check=False)
    if result.returncode != 0:
        return None, None, None
    parts = [p.strip() for p in result.stdout.strip().split(",")]
    try:
        return int(parts[0]), int(parts[1]), int(parts[2])
    except (IndexError, ValueError):
        return None, None, None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--ssh", required=True)
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--timeout", type=int, default=1200)
    ap.add_argument("--token-env", default="RESCENE_API_TOKEN")
    args = ap.parse_args()

    token = os.environ[args.token_env]
    project = request("GET", f"/v1/projects/{args.project}", token)
    assets = [a["id"] for a in project["assets"] if a["status"] == "READY"]
    half = len(assets) // 2
    groups = {"A": assets[:half], "B": assets[half : half * 2]}
    print(f"ready={len(assets)} sizes={ {k: len(v) for k, v in groups.items()} }", flush=True)

    jobs = {}
    for name, group in groups.items():
        created = request("POST", f"/v1/projects/{args.project}/jobs", token,
                          {"asset_ids": group, "profile": "fast"})
        jobs[name] = {"id": created["id"], "status": created["status"]}
        print(f"submitted {name}: {created['id']} {created['status']}", flush=True)

    out = args.out
    os.makedirs(out, exist_ok=True)
    rows = []
    peak = 0
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        used, total, util = gpu(args.ssh)
        if used is not None:
            peak = max(peak, used)
        states = {}
        for name, job in list(jobs.items()):
            detail = request("GET", f"/v1/jobs/{job['id']}", token)
            jobs[name].update(
                {
                    "status": detail["status"],
                    "stage": detail.get("stage"),
                    "error_code": detail.get("error_code"),
                    "started_at": detail.get("started_at"),
                    "finished_at": detail.get("finished_at"),
                }
            )
            states[name] = detail["status"]
        running = sum(1 for s in states.values() if s == "RUNNING")
        rows.append(
            {
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "used_mib": used,
                "total_mib": total,
                "util_pct": util,
                "running": running,
                **states,
            }
        )
        print(f"{rows[-1]['at']} used={used} util={util} running={running} {states}", flush=True)
        if all(s not in ("QUEUED", "RUNNING") for s in states.values()):
            break
        time.sleep(args.interval)

    with open(os.path.join(out, "gpu.csv"), "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    with open(os.path.join(out, "jobs.json"), "w", encoding="utf-8") as handle:
        json.dump(
            {
                "project": args.project,
                "jobs": jobs,
                "peak_used_mib": peak,
                "samples": len(rows),
                "max_concurrent_running": max(r["running"] for r in rows),
            },
            handle,
            ensure_ascii=False,
            indent=2,
        )
    print(f"peak {peak} MiB, {len(rows)} samples, wrote {out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

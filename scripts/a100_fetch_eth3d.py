"""Fetch and verify the ETH3D rig archives with parallel ranged requests.

The study host reaches `eth3d.ethz.ch` at roughly 11 KB/s per connection, so each
archive is split into ranged chunks that are fetched concurrently and then
concatenated. Every archive is verified against the pinned SHA-256 before it is
accepted, and a resume skips chunks that already match their expected length.

Usage:
  scripts/a100_fetch_eth3d.py --output /home/loch/rescene-data/eth3d/archives \
      --manifest configs/datasets/eth3d-rig-archives.json [--workers 16] [--skip-scan-eval]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = "https://eth3d.ethz.ch/data"
SCENES = ("delivery_area", "playground", "terrains", "forest")
KINDS = ("undistorted", "scan_eval")


def name(scene: str, kind: str) -> str:
    return f"{scene}_rig_{kind}.7z"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def chunk_ranges(total: int, count: int) -> list[tuple[int, int]]:
    size = max(1, total // count)
    starts = [index * size for index in range(count)]
    ranges = []
    for index, start in enumerate(starts):
        stop = total - 1 if index == len(starts) - 1 else starts[index + 1] - 1
        ranges.append((start, stop))
    return ranges


def fetch_chunk(url: str, start: int, stop: int, path: Path, attempts: int = 8) -> None:
    """Download one byte range with curl, resuming inside the chunk after a reset."""
    expected = stop - start + 1
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, attempts + 1):
        have = path.stat().st_size if path.is_file() else 0
        if have > expected:
            path.unlink()
            have = 0
        if have == expected:
            return
        staging = path.with_suffix(f"{path.suffix}.partial")
        completed = subprocess.run(
            [
                "curl",
                "-sS",
                "--fail",
                "--location",
                "--retry",
                "3",
                "--retry-delay",
                "2",
                "--connect-timeout",
                "30",
                "--max-time",
                "900",
                "--speed-limit",
                "1024",
                "--speed-time",
                "90",
                "--range",
                f"{start + have}-{stop}",
                "--output",
                str(staging),
                url,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if staging.is_file() and staging.stat().st_size:
            with path.open("ab") as stream:
                stream.write(staging.read_bytes())
            staging.unlink()
        if path.is_file() and path.stat().st_size == expected:
            return
        detail = completed.stderr.strip()[-300:]
        if attempt == attempts:
            raise RuntimeError(f"chunk {start}-{stop} failed after {attempts} attempts: {detail}")
        print(json.dumps({"retry": path.name, "attempt": attempt, "error": detail}), flush=True)
        time.sleep(min(30, 2 * attempt))


def fetch(entry: dict, output: Path, workers: int, chunks: int) -> dict:
    target = output / entry["file"]
    if target.is_file() and sha256_file(target) == entry["sha256"]:
        return {"file": entry["file"], "status": "cached", "bytes": entry["bytes"]}
    if target.is_file():
        target.unlink()
    parts = output / f".{entry['file']}.parts"
    ranges = chunk_ranges(entry["bytes"], chunks)
    url = f"{BASE}/{entry['file']}"
    started = time.monotonic()
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(fetch_chunk, url, start, stop, parts / f"{index:04d}")
            for index, (start, stop) in enumerate(ranges)
        ]
        for future in futures:
            future.result()
            done += 1
            if done % 8 == 0 or done == len(ranges):
                print(json.dumps({"archive": entry["file"], "chunks": f"{done}/{len(ranges)}"}), flush=True)
    staging = output / f".{entry['file']}.concat"
    with staging.open("wb") as stream:
        for index in range(len(ranges)):
            stream.write((parts / f"{index:04d}").read_bytes())
    digest = sha256_file(staging)
    if digest != entry["sha256"]:
        staging.unlink()
        raise ValueError(f"{entry['file']} SHA-256 mismatch: {digest}")
    os.replace(staging, target)
    shutil.rmtree(parts)
    elapsed = time.monotonic() - started
    return {
        "file": entry["file"],
        "status": "downloaded",
        "bytes": entry["bytes"],
        "seconds": round(elapsed, 1),
        "kib_per_second": round(entry["bytes"] / 1024 / max(elapsed, 1e-6), 1),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--chunks", type=int, default=64)
    parser.add_argument("--skip-scan-eval", action="store_true")
    parser.add_argument("--only", action="append")
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    if isinstance(manifest, dict):
        manifest = manifest["archives"]
    wanted = {name(scene, kind) for scene in SCENES for kind in KINDS}
    if args.skip_scan_eval:
        wanted = {item for item in wanted if "scan_eval" not in item}
    if args.only:
        wanted &= set(args.only)
    entries = [entry for entry in manifest if entry["file"] in wanted]
    if len(entries) != len(wanted):
        raise SystemExit(f"Manifest is missing archives: {sorted(wanted - {e['file'] for e in entries})}")
    args.output.mkdir(parents=True, exist_ok=True)
    total = sum(entry["bytes"] for entry in entries)
    print(json.dumps({"archives": len(entries), "bytes": total, "workers": args.workers}), flush=True)
    results = []
    for entry in entries:
        result = fetch(entry, args.output, args.workers, args.chunks)
        results.append(result)
        print(json.dumps(result), flush=True)
    print(json.dumps({"complete": True, "files": results}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Fetch the MV-DUSt3R+ checkpoint with parallel ranged requests.

`hf-mirror.com` answers with a signed redirect to the Xet bridge, which only reaches a
useful rate when many ranges are pulled concurrently (2.5 MB/s at 16 connections versus
108 KB/s single stream). The signed URL expires, so every chunk failure re-resolves it
once before giving up. The result is accepted only when its SHA-256 matches the pinned
value in `configs/datasets/mvdust3r-weights.json`.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from concurrent.futures import ThreadPoolExecutor  # noqa: E402

from a100_fetch_eth3d import chunk_ranges, fetch_chunk, sha256_file  # noqa: E402


def _error(future) -> str | None:
    """Return a failure description without letting one chunk abort the wave."""
    try:
        future.result()
    except Exception as error:  # noqa: BLE001 - the retry path needs the message
        return f"{type(error).__name__}: {error}"
    return None


def resolve(url: str) -> str:
    completed = subprocess.run(
        ["curl", "-s", "-o", "/dev/null", "-w", "%{redirect_url}", "--max-time", "60", url],
        capture_output=True,
        text=True,
        check=False,
    )
    location = completed.stdout.strip()
    if completed.returncode != 0 or not location.startswith("https://"):
        raise RuntimeError(f"Cannot resolve the download redirect: {completed.stderr.strip()[-300:]}")
    return location


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--chunks", type=int, default=256)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    target = args.output / manifest["file"]
    if target.is_file() and sha256_file(target) == manifest["sha256"]:
        print(json.dumps({"file": manifest["file"], "status": "cached"}))
        return 0
    args.output.mkdir(parents=True, exist_ok=True)
    parts = args.output / f".{manifest['file']}.parts"
    ranges = chunk_ranges(manifest["bytes"], args.chunks)
    started = time.monotonic()
    pending = [
        (index, start, stop)
        for index, (start, stop) in enumerate(ranges)
        if not (
            (parts / f"{index:04d}").is_file()
            and (parts / f"{index:04d}").stat().st_size == stop - start + 1
        )
    ]
    print(json.dumps({"chunks_pending": len(pending), "chunks_total": len(ranges)}), flush=True)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for wave in range(0, len(pending), args.workers):
            batch = pending[wave : wave + args.workers]
            for attempt in (1, 2):
                url = resolve(manifest["url"])
                futures = {
                    pool.submit(fetch_chunk, url, start, stop, parts / f"{index:04d}"): index
                    for index, start, stop in batch
                }
                failed = [index for future, index in futures.items() if _error(future)]
                if not failed:
                    break
                print(json.dumps({"wave_retry": wave, "failed": failed}), flush=True)
                if attempt == 2:
                    raise SystemExit(f"chunks failed after a redirect refresh: {failed}")
            done = sum(item.stat().st_size for item in parts.glob("*") if item.is_file())
            print(
                json.dumps(
                    {
                        "chunks": f"{min(wave + args.workers, len(pending))}/{len(pending)}",
                        "bytes": done,
                        "kib_per_second": round(done / 1024 / max(time.monotonic() - started, 1e-6), 1),
                    }
                ),
                flush=True,
            )
    staging = args.output / f".{manifest['file']}.concat"
    with staging.open("wb") as stream:
        for index in range(len(ranges)):
            stream.write((parts / f"{index:04d}").read_bytes())
    digest = sha256_file(staging)
    if digest != manifest["sha256"]:
        staging.unlink()
        raise SystemExit(f"SHA-256 mismatch: {digest} != {manifest['sha256']}")
    staging.replace(target)
    for item in parts.glob("*"):
        item.unlink()
    parts.rmdir()
    print(
        json.dumps(
            {
                "file": manifest["file"],
                "status": "downloaded",
                "bytes": manifest["bytes"],
                "seconds": round(time.monotonic() - started, 1),
                "sha256": digest,
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

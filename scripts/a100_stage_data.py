"""Extract the ETH3D rig archives and freeze the A100 study subsets.

Runs on the study host after `scripts/a100_fetch_eth3d.py` has verified the pinned
archives. Extraction is idempotent, `freeze_manyview.freeze` publishes each subset
directory atomically, and the reference assets are symlinked rather than copied.

Layout produced under `<eth3d-root>`:

  archives/<scene>_rig_{undistorted,scan_eval}.7z
  unpacked/<scene>/{images,rig_calibration_undistorted,rig_scan_eval,masks_*}
  ready/<scene>/{frozen.json,80,160,250}
  reference/<scene>/{rig_calibration_undistorted,rig_scan_eval,masks_*}
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

SCENES = ("delivery_area", "playground", "terrains", "forest")
REFERENCE_PATHS = (
    "rig_calibration_undistorted",
    "rig_scan_eval",
    "masks_for_images",
    "masks_for_cameras",
)


def emit(value: object) -> None:
    print(json.dumps(value, sort_keys=True), flush=True)


def root() -> Path:
    return Path(os.environ.get("RESCENE_ROOT", Path.cwd())).resolve()


def extract(archive: Path, destination: Path, scene: str, marker: str) -> None:
    """Extract one archive; `marker` is the directory that archive must provide."""
    scene_dir = destination / scene
    if (scene_dir / marker).is_dir():
        emit({"scene": scene, "archive": archive.name, "extract": "cached"})
        return
    started = time.monotonic()
    completed = subprocess.run(
        ["7z", "x", "-y", f"-o{destination}", str(archive)], capture_output=True, text=True, check=False
    )
    if completed.returncode != 0:
        raise RuntimeError(f"7z failed for {archive.name}: {completed.stderr.strip()[-2000:]}")
    if not (scene_dir / marker).is_dir():
        raise RuntimeError(f"{archive.name} did not extract {scene}/{marker}")
    emit({"scene": scene, "archive": archive.name, "extract": "ok", "seconds": round(time.monotonic() - started, 1)})


def freeze(scene: str, unpacked: Path, ready: Path, sizes: list[int], validation_count: int) -> dict:
    output = ready / scene
    frozen = output / "frozen.json"
    if frozen.is_file():
        data = json.loads(frozen.read_text(encoding="utf-8"))
        have = sorted(int(size) for size in data.get("subsets", {}))
        if have == sorted(sizes):
            emit({"scene": scene, "freeze": "cached", "subsets": have})
            return data
        shutil.rmtree(output)
    elif output.exists():
        shutil.rmtree(output)
    sys.path.insert(0, str(root() / "scripts"))
    from freeze_manyview import freeze as run_freeze

    started = time.monotonic()
    data = run_freeze(unpacked / scene / "images", output, sizes, validation_count, eth3d_rig=True)
    emit(
        {
            "scene": scene,
            "freeze": "ok",
            "seconds": round(time.monotonic() - started, 1),
            "eligible": data["eligible_count"],
            "validation": len(data["validation_source_ids"]),
            "subsets": {size: len(entry["selected_sources"]) for size, entry in data["subsets"].items()},
        }
    )
    return data


def link_reference(scene: str, unpacked: Path, reference: Path) -> None:
    target = reference / scene
    target.mkdir(parents=True, exist_ok=True)
    for name in REFERENCE_PATHS:
        source = unpacked / scene / name
        if not source.exists():
            continue
        link = target / name
        if link.is_symlink() or link.exists():
            if link.resolve() == source.resolve():
                continue
            if link.is_dir() and not link.is_symlink():
                shutil.rmtree(link)
            else:
                link.unlink()
        link.symlink_to(source, target_is_directory=True)
    emit({"scene": scene, "reference": "linked"})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--eth3d-root", type=Path, required=True)
    parser.add_argument("--sizes", type=int, nargs="+", default=[80, 160, 250])
    parser.add_argument("--validation-count", type=int, default=8)
    parser.add_argument("--scenes", nargs="+", default=list(SCENES))
    args = parser.parse_args()
    archives = args.eth3d_root / "archives"
    unpacked = args.eth3d_root / "unpacked"
    ready = args.eth3d_root / "ready"
    reference = args.eth3d_root / "reference"
    unpacked.mkdir(parents=True, exist_ok=True)
    ready.mkdir(parents=True, exist_ok=True)
    reference.mkdir(parents=True, exist_ok=True)
    for scene in args.scenes:
        for kind, marker in (("undistorted", "images"), ("scan_eval", "rig_scan_eval")):
            archive = archives / f"{scene}_rig_{kind}.7z"
            if not archive.is_file():
                raise FileNotFoundError(f"Missing verified archive: {archive}")
            extract(archive, unpacked, scene, marker)
        freeze(scene, unpacked, ready, args.sizes, args.validation_count)
        link_reference(scene, unpacked, reference)
    emit({"staged": list(args.scenes), "eth3d_root": str(args.eth3d_root)})
    return 0


if __name__ == "__main__":
    sys.exit(main())

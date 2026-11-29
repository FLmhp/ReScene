"""Verify one batch: frozen input identity, spec preflight, and the split invariants."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

VALIDATION_COUNTS = {"a100": 8, "4090": 3}


def main() -> int:
    work = Path(sys.argv[1]).resolve()
    root = work / "root"
    fixtures = json.loads((work / "fixtures.json").read_text(encoding="utf-8"))
    device = fixtures["device"]
    failures: list[str] = []
    summary: dict[str, object] = {"device": device, "scenes": {}}
    for scene, entry in sorted(fixtures["scenes"].items()):
        directory = Path(entry["path"])
        images = sorted(path.name for path in directory.iterdir() if path.is_file())
        if images != entry["selected_sources"]:
            failures.append(f"{scene}: selected_sources differ from the copied files")
        hashes = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in images}
        if hashes != entry["source_sha256"]:
            failures.append(f"{scene}: source_sha256 differs from the copied files")
        expected_validation = VALIDATION_COUNTS[device]
        if device == "4090" and scene == "playground":
            expected_validation = 2
        validation = entry["validation"]["sources"]
        if len(validation) != expected_validation:
            failures.append(f"{scene}: {len(validation)} validation sources, expected {expected_validation}")
        summary["scenes"][scene] = {"images": len(images), "validation": len(validation)}

    if device == "a100":
        frozen_root = Path(fixtures["frozen_root"])
        source_root = Path(fixtures["eth3d_root"]) / "ready"
        for scene in sorted(fixtures["scenes"]):
            batch = json.loads((frozen_root / scene / "frozen.json").read_text(encoding="utf-8"))
            original = json.loads((source_root / scene / "frozen.json").read_text(encoding="utf-8"))
            subset = batch["subsets"]["80"]
            if sorted(batch["subsets"]) != ["160", "250", "80"]:
                failures.append(f"{scene}: frozen subsets are {sorted(batch['subsets'])}")
            if batch["subsets"]["160"] != original["subsets"]["160"]:
                failures.append(f"{scene}: the 160 subset changed")
            if batch["subsets"]["250"] != original["subsets"]["250"]:
                failures.append(f"{scene}: the 250 subset changed")
            if subset["frame_limit"] != 80 or len(subset["selected_sources"]) != 80:
                failures.append(f"{scene}: the 80 subset is not the 80-frame window")
            summary["scenes"][scene]["frozen_80"] = subset["frame_limit"]

    specs = sorted((work / "specs").rglob("*.json"))
    preflight = work / "preflight"
    preflight.mkdir(parents=True, exist_ok=True)
    groups: dict[tuple, list[tuple[str, str]]] = {}
    for spec_path in specs:
        completed = subprocess.run(
            [sys.executable, str(root / "scripts" / "route_experiments_v3.py"), str(spec_path), "--preflight"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            failures.append(f"preflight failed: {spec_path.name}: {completed.stderr.strip()[-500:]}")
            continue
        payload = json.loads(completed.stdout)
        destination = preflight / f"{spec_path.parent.name}--{spec_path.stem}.json"
        destination.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        selection = payload["selection"]
        train = selection["train_source_ids"]
        held_out = selection["validation_source_ids"]
        if set(train) & set(held_out):
            failures.append(f"train/val overlap: {spec_path.name}")
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        group = (spec["group"]["scene_id"], spec["group"]["seed"], spec["steps"], spec["group"]["stage"])
        digest = hashlib.sha256(json.dumps(selection, sort_keys=True).encode("utf-8")).hexdigest()
        groups.setdefault(group, []).append((spec["candidate_id"], digest))

    for group, items in sorted(groups.items(), key=lambda item: str(item[0])):
        if len({digest for _, digest in items}) != 1:
            failures.append(f"selection differs inside {group}: {items}")
    summary["specs"] = [path.name for path in specs]
    summary["groups"] = {str(key): [name for name, _ in value] for key, value in sorted(groups.items(), key=lambda i: str(i[0]))}
    summary["failures"] = failures
    print(json.dumps(summary, indent=2, ensure_ascii=False, sort_keys=True))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image

from scripts import build_contiguous_fixtures as builder
from scripts import dual_gpu_route_study as study
from scripts.route_experiments_v3 import trial_config

COMMIT = "b" * 40
BATCH = "dual-route-20261129T000000Z-" + COMMIT[:12]
ENVIRONMENT = {
    "python": "3.11.9",
    "platform": "Linux-test",
    "source_tree_sha256": "1" * 64,
    "vendor_source_tree_sha256": {"vggt": "2" * 64},
    "vggt_checkpoint_sha256": "3" * 64,
    "vggsfm_tracker_sha256": "4" * 64,
    "dinov2_checkpoint_sha256": "5" * 64,
}


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_work(tmp_path: Path) -> Path:
    work = tmp_path / BATCH
    write_json(work / "archive" / "environment-lock.json", dict(ENVIRONMENT))
    return work


def make_images(directory: Path, count: int) -> Path:
    directory.mkdir(parents=True)
    for index in range(count):
        Image.new("RGB", (4, 4), (index, index, index)).save(directory / f"{index:03d}.png")
    return directory


def make_config(tmp_path: Path, value: dict) -> Path:
    path = tmp_path / "fixtures-config.json"
    write_json(path, value)
    return path


def test_4090_batch_copies_the_contiguous_window_and_refuses_to_repeat(tmp_path):
    work = make_work(tmp_path)
    golden = make_images(tmp_path / "golden", 13)
    playground = make_images(tmp_path / "playground", 12)
    config = make_config(
        tmp_path,
        {
            "device": "4090",
            "source_commit": COMMIT,
            "eth3d_root": None,
            "scenes": {
                "golden-kitchen": {"source": str(golden), "views": 12, "validation": [0, 5, 11]},
                "playground": {"source": str(playground), "views": 12, "validation": [0, 11]},
            },
        },
    )
    result = builder.build(config, work)

    inputs = work / "inputs" / "golden-kitchen"
    copied = sorted(path.name for path in inputs.iterdir())
    assert copied == [f"{index:03d}.png" for index in range(12)]
    fixtures = read_json(work / "fixtures.json")
    assert fixtures["eth3d_root"] is None
    assert fixtures["route_overrides"] == {"fast-colmap-sparse-v1": {"colmap_mapper": "global"}}
    assert fixtures["scenes"]["golden-kitchen"]["selected_sources"] == copied
    assert fixtures["scenes"]["golden-kitchen"]["validation"] == {"sources": [0, 5, 11]}
    assert fixtures["scenes"]["golden-kitchen"]["source_sha256"] == {name: digest(inputs / name) for name in copied}
    assert fixtures["scenes"]["playground"]["validation"] == {"sources": [0, 11]}
    assert len(fixtures["scenes"]["playground"]["selected_sources"]) == 12

    # The study must accept the envelope and resolve the same frozen identity.
    loaded = study.load_fixtures(work / "fixtures.json", work)
    context = study.scene_context(loaded, "golden-kitchen")
    assert context["selected_sources"] == copied
    assert context["validation"]["sources"] == [0, 5, 11]
    assert result["scenes"]["golden-kitchen"]["views"] == 12

    with pytest.raises(FileExistsError, match="Refusing to overwrite"):
        builder.build(config, work)


def test_4090_training_pairs_cover_every_seed(tmp_path):
    work = make_work(tmp_path)
    golden = make_images(tmp_path / "golden", 12)
    config = make_config(
        tmp_path,
        {
            "device": "4090",
            "source_commit": COMMIT,
            "eth3d_root": None,
            "scenes": {"golden-kitchen": {"source": str(golden), "views": 12, "validation": [0, 5, 11]}},
        },
    )
    result = builder.build(config, work)

    lock = work / "archive" / "environment-lock.json"
    expected = []
    for seed in (42, 43, 44):
        expected += [
            f"golden-kitchen-12-fast-vggt-v1-base-s{seed}-7000",
            f"golden-kitchen-12-fast-vggt-v1-opt-s{seed}-7000",
        ]
    assert result["specs"] == [str(work / "specs" / "training-opt" / f"{name}.json") for name in expected]
    for index, seed in enumerate((42, 43, 44)):
        base = read_json(work / "specs" / "training-opt" / f"golden-kitchen-12-fast-vggt-v1-base-s{seed}-7000.json")
        optimized = read_json(work / "specs" / "training-opt" / f"golden-kitchen-12-fast-vggt-v1-opt-s{seed}-7000.json")
        for spec in (base, optimized):
            assert spec["fast_geometry_backend"] == "vggt"
            assert spec["profile"] == "fast"
            assert spec["steps"] == 7000
            assert spec["seed"] == seed
            assert spec["size"] == 12
            assert spec["frame_limit"] == 12
            assert spec["allow_missing_validation"] is False
            assert spec["retain_frozen_sources"] is True
            assert spec["keep_artifacts"] is True
            assert spec["selected_sources"] == [f"{position:03d}.png" for position in range(12)]
            assert spec["validation"] == {"sources": [0, 5, 11]}
            assert spec["environment_lock"] == str(lock)
            assert spec["environment_lock_sha256"] == digest(lock)
        assert base["overrides"] == {}
        assert optimized["overrides"] == {"gsplat_packed": True, "gsplat_train_workers": 4}
        assert base["candidate_id"] == expected[index * 2]
        assert optimized["candidate_id"] == expected[index * 2 + 1]
        assert base["group"] == optimized["group"]
        assert base["group"]["route"] == "fast-vggt-v1"
        assert base["group"]["seed"] == seed
        assert base["group"]["stage"] == "training-opt"

        baseline_config = trial_config(base)
        optimized_config = trial_config(optimized)
        assert baseline_config.gsplat_packed is False
        assert baseline_config.gsplat_train_workers is None
        assert optimized_config.gsplat_packed is True
        assert optimized_config.gsplat_train_workers == 4
        assert optimized_config.gsplat_steps == baseline_config.gsplat_steps == 7000

    wave = read_json(work / "plans" / "training-opt" / "wave-01.json")
    opt_only = read_json(work / "plans" / "training-opt" / "wave-opt-only.json")
    assert [entry["name"] for entry in wave] == expected
    assert [entry["name"] for entry in opt_only] == expected[1::2]
    assert result["plans"] == [
        str(work / "plans" / "training-opt" / "wave-01.json"),
        str(work / "plans" / "training-opt" / "wave-opt-only.json"),
    ]
    for entry in wave + opt_only:
        assert entry["profile"] == "fast"
        assert entry["repeat"] == 1
        assert entry["expected_write_bytes"] == 5368709120
        assert entry["wall_estimate_seconds"] == 2400


def make_rig(root: Path, timestamps: list[int], *, incomplete: int | None = None) -> Path:
    for index, timestamp in enumerate(timestamps):
        for camera in builder.RIG_CAMERAS:
            if incomplete is not None and index == incomplete and camera == 7:
                continue
            directory = root / f"images_rig_cam{camera}_undistorted"
            directory.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (4, 4), (camera, 0, 0)).save(directory / f"{timestamp}.png")
    return root


def make_a100_eth3d(tmp_path: Path, *, count: int = 21, scene: str = "delivery_area", window: int = 20) -> Path:
    """Build an ETH3D-like rig where the last timestamp lacks camera 7."""
    eth3d = tmp_path / "eth3d"
    stamps = [1_477_843_917_000_000_000 + index * 1_000_000_000 for index in range(count)]
    rig = make_rig(eth3d / "unpacked" / scene / "images", stamps, incomplete=count - 1)
    window = stamps[:window]
    origins = {
        f"{timestamp:020d}_cam{camera:02d}.png": {
            "camera": camera,
            "timestamp_ns": timestamp,
            "path": f"images_rig_cam{camera}_undistorted/{timestamp}.png",
        }
        for timestamp in window
        for camera in builder.RIG_CAMERAS
    }
    model = eth3d / "reference" / scene / "rig_calibration_undistorted"
    model.mkdir(parents=True)
    lines = []
    for index, (_name, origin) in enumerate(sorted(origins.items())):
        lines.append(
            f"{index + 1} 1 0 0 0 {-float(index % 10)} {-float(index // 10)} {-float(index // 40)} 1 {origin['path']}"
        )
        lines.append("")
    (model / "images.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    ground_truth = eth3d / "reference" / scene / "rig_scan_eval" / "scan_alignment.mlp"
    ground_truth.parent.mkdir(parents=True)
    ground_truth.write_bytes(b"mlp")
    (eth3d / "evaluator").write_bytes(b"evaluator")
    wide = {
        str(size): {
            "scene": str(eth3d / "ready" / scene / str(size)),
            "scene_id": scene,
            "selected_sources": [f"{size:03d}-{index:03d}.png" for index in range(size)],
            "source_sha256": dict.fromkeys((f"{size:03d}-{index:03d}.png" for index in range(size)), "0" * 64),
            "validation": {"sources": [0, 1, 2, 3, 4, 5, 6, 7]},
            "frame_limit": size,
        }
        for size in (160, 250)
    }
    write_json(
        eth3d / "ready" / scene / "frozen.json",
        {
            "source_root": str(rig),
            "ordering": "relative-filename",
            "source_count": (count - 1) * 4,
            "eligible_count": (count - 1) * 4,
            "validation_source_ids": ["old-source.png"],
            "subsets": {**wide, "80": {"selected_sources": ["old.png"], "frame_limit": 80}},
            "selected_source_origins": {"old.png": {"camera": 4, "timestamp_ns": 1, "path": "old/1.png"}},
        },
    )
    return eth3d


def test_4090_twenty_four_frame_window_uses_its_own_size(tmp_path):
    work = make_work(tmp_path)
    golden = make_images(tmp_path / "golden", 25)
    config = make_config(
        tmp_path,
        {
            "device": "4090",
            "source_commit": COMMIT,
            "eth3d_root": None,
            "training_overrides": {"preprocess_max_side": 2000},
            "scenes": {"golden-kitchen": {"source": str(golden), "views": 24, "validation": [0, 11, 23]}},
        },
    )
    result = builder.build(config, work)

    assert result["scenes"]["golden-kitchen"]["views"] == 24
    names = [Path(path).stem for path in result["specs"]]
    assert len(names) == 6
    assert all("-24-" in name for name in names)
    base = read_json(work / "specs" / "training-opt" / "golden-kitchen-24-fast-vggt-v1-base-s42-7000.json")
    optimized = read_json(work / "specs" / "training-opt" / "golden-kitchen-24-fast-vggt-v1-opt-s42-7000.json")
    assert base["frame_limit"] == 24
    assert base["overrides"] == {"preprocess_max_side": 2000}
    assert optimized["overrides"] == {
        "preprocess_max_side": 2000,
        "gsplat_packed": True,
        "gsplat_train_workers": 4,
    }
    assert trial_config(optimized).preprocess_max_side == 2000
    assert trial_config(optimized).gsplat_packed is True


def test_a100_sixteen_hundred_window_uses_its_own_subset(tmp_path):
    work = make_work(tmp_path)
    eth3d = make_a100_eth3d(tmp_path, count=41, window=40)
    config = make_config(
        tmp_path,
        {
            "device": "a100",
            "source_commit": COMMIT,
            "eth3d_root": str(eth3d),
            "official": {"evaluator": str(eth3d / "evaluator")},
            "scenes": {
                "delivery_area": {
                    "views": 160,
                    "timestamps": 40,
                    "validation": [0, 21, 42, 63, 84, 105, 126, 159],
                }
            },
        },
    )
    result = builder.build(config, work)

    assert result["scenes"]["delivery_area"]["views"] == 160
    frozen = read_json(work / "fixtures" / "eth3d-ready" / "delivery_area" / "frozen.json")
    assert len(frozen["subsets"]["160"]["selected_sources"]) == 160
    assert frozen["subsets"]["160"]["frame_limit"] == 160
    assert frozen["subsets"]["160"]["validation"] == {"sources": [0, 21, 42, 63, 84, 105, 126, 159]}
    spec = read_json(work / "specs" / "training-opt" / "delivery_area-160-fast-vggt-v1-base-s42-7000.json")
    assert spec["size"] == 160
    assert spec["frame_limit"] == 160
    assert spec["overrides"] == {"max_frames": 160}


def test_a100_batch_rebuilds_the_eighty_subset_and_keeps_the_original_manifest(tmp_path):
    work = make_work(tmp_path)
    eth3d = make_a100_eth3d(tmp_path)
    original = eth3d / "ready" / "delivery_area" / "frozen.json"
    original_bytes = original.read_bytes()
    config = make_config(
        tmp_path,
        {
            "device": "a100",
            "source_commit": COMMIT,
            "eth3d_root": str(eth3d),
            "official": {"evaluator": str(eth3d / "evaluator")},
            "scenes": {"delivery_area": {"views": 80, "timestamps": 20, "validation": [0, 11, 22, 33, 44, 55, 66, 79]}},
        },
    )
    result = builder.build(config, work)

    # The batch also writes the six training-opt specs from the same frozen window.
    assert [Path(path).name for path in result["specs"]] == [
        f"delivery_area-80-fast-vggt-v1-{arm}-s{seed}-7000.json" for seed in (42, 43, 44) for arm in ("base", "opt")
    ]
    inputs = work / "inputs" / "delivery_area"
    names = sorted(path.name for path in inputs.iterdir())
    assert len(names) == 80
    assert names[0] == "01477843917000000000_cam04.png"
    assert names[-1] == "01477843936000000000_cam07.png"
    for name in names:
        assert len(name.split("_")[0]) == 20 and name.split("_")[0].isdecimal()

    fixtures = read_json(work / "fixtures.json")
    assert fixtures["frozen_root"] == str(work / "fixtures" / "eth3d-ready")
    assert fixtures["route_overrides"] == {"fast-colmap-sparse-v1": {"colmap_mapper": "global"}}
    assert fixtures["scenes"]["delivery_area"]["selected_sources"] == names
    assert fixtures["scenes"]["delivery_area"]["validation"] == {"sources": [0, 11, 22, 33, 44, 55, 66, 79]}
    assert fixtures["scenes"]["delivery_area"]["source_sha256"] == {name: digest(inputs / name) for name in names}

    batch = read_json(work / "fixtures" / "eth3d-ready" / "delivery_area" / "frozen.json")
    assert sorted(batch["subsets"]) == ["160", "250", "80"]
    subset = batch["subsets"]["80"]
    assert subset["frame_limit"] == 80
    assert subset["scene"] == str(inputs)
    assert subset["scene_id"] == "delivery_area"
    assert subset["selected_sources"] == names
    assert subset["validation"] == {"sources": [0, 11, 22, 33, 44, 55, 66, 79]}
    assert batch["validation_source_ids"] == [names[index] for index in (0, 11, 22, 33, 44, 55, 66, 79)]
    assert len(batch["selected_source_origins"]) == 81
    assert batch["selected_source_origins"]["old.png"] == {"camera": 4, "timestamp_ns": 1, "path": "old/1.png"}
    assert batch["selected_source_origins"][names[0]] == {
        "camera": 4,
        "timestamp_ns": 1_477_843_917_000_000_000,
        "path": "images_rig_cam4_undistorted/1477843917000000000.png",
    }
    assert batch["subsets"]["160"] == read_json(original)["subsets"]["160"]
    assert batch["subsets"]["250"] == read_json(original)["subsets"]["250"]
    assert original.read_bytes() == original_bytes

    with pytest.raises(FileExistsError, match="Refusing to overwrite"):
        builder.build(config, work)


def test_a100_training_pairs_exist_only_for_delivery_area(tmp_path):
    work = make_work(tmp_path)
    make_a100_eth3d(tmp_path)
    make_a100_eth3d(tmp_path, scene="playground")
    config = make_config(
        tmp_path,
        {
            "device": "a100",
            "source_commit": COMMIT,
            "eth3d_root": str(tmp_path / "eth3d"),
            "official": {"evaluator": str(tmp_path / "eth3d" / "evaluator")},
            "scenes": {
                "delivery_area": {"views": 80, "timestamps": 20, "validation": [0, 11, 22, 33, 44, 55, 66, 79]},
                "playground": {"views": 80, "timestamps": 20, "validation": [0, 11, 22, 33, 44, 55, 66, 79]},
            },
        },
    )
    result = builder.build(config, work)

    expected = []
    for seed in (42, 43, 44):
        expected += [
            f"delivery_area-80-fast-vggt-v1-base-s{seed}-7000",
            f"delivery_area-80-fast-vggt-v1-opt-s{seed}-7000",
        ]
    assert result["specs"] == [str(work / "specs" / "training-opt" / f"{name}.json") for name in expected]
    assert not any("playground" in str(path) for path in result["specs"])
    for index, seed in enumerate((42, 43, 44)):
        base = read_json(work / "specs" / "training-opt" / f"delivery_area-80-fast-vggt-v1-base-s{seed}-7000.json")
        optimized = read_json(work / "specs" / "training-opt" / f"delivery_area-80-fast-vggt-v1-opt-s{seed}-7000.json")
        for spec in (base, optimized):
            assert spec["seed"] == seed
            assert spec["size"] == 80
            assert spec["frame_limit"] == 80
            assert spec["validation"] == {"sources": [0, 11, 22, 33, 44, 55, 66, 79]}
            assert spec["official_assets"]["evaluator"] == str(tmp_path / "eth3d" / "evaluator")
        assert base["overrides"] == {}
        assert optimized["overrides"] == {"gsplat_packed": True, "gsplat_train_workers": 4}
        assert optimized["candidate_id"] == expected[index * 2 + 1]
        assert trial_config(optimized).gsplat_packed is True

    wave = read_json(work / "plans" / "training-opt" / "wave-01.json")
    opt_only = read_json(work / "plans" / "training-opt" / "wave-opt-only.json")
    assert [entry["name"] for entry in wave] == expected
    assert [entry["name"] for entry in opt_only] == expected[1::2]


def test_a100_batch_rejects_a_short_rig_before_writing(tmp_path):
    work = make_work(tmp_path)
    eth3d = make_a100_eth3d(tmp_path, count=20)
    config = make_config(
        tmp_path,
        {
            "device": "a100",
            "source_commit": COMMIT,
            "eth3d_root": str(eth3d),
            "scenes": {"delivery_area": {"views": 80, "timestamps": 20, "validation": [0, 11, 22, 33, 44, 55, 66, 79]}},
        },
    )
    with pytest.raises(ValueError, match="complete timestamps, need 20"):
        builder.build(config, work)
    assert not (work / "inputs").exists()
    assert not (work / "fixtures.json").exists()


def test_a100_window_rejects_an_unknown_timestamp_count(tmp_path):
    work = make_work(tmp_path)
    eth3d = make_a100_eth3d(tmp_path)
    config = make_config(
        tmp_path,
        {
            "device": "a100",
            "source_commit": COMMIT,
            "eth3d_root": str(eth3d),
            "scenes": {"delivery_area": {"views": 8, "timestamps": 2, "validation": [0, 1, 2, 3, 4, 5, 6, 7]}},
        },
    )
    with pytest.raises(ValueError, match=r"timestamps must be one of \(20, 40\)"):
        builder.build(config, work)


def test_frozen_origin_conflicts_are_rejected(tmp_path):
    destination = tmp_path / "inputs" / "delivery_area"
    origin = {"camera": 4, "timestamp_ns": 1, "path": "images_rig_cam4_undistorted/1.png"}
    frozen = {"selected_source_origins": {"00000000000000000001_cam04.png": dict(origin, path="other/1.png")}}
    with pytest.raises(ValueError, match="conflicts with the batch window"):
        builder.merge_frozen(
            "delivery_area",
            frozen,
            destination,
            ["00000000000000000001_cam04.png"],
            {"00000000000000000001_cam04.png": "0" * 64},
            {"00000000000000000001_cam04.png": origin},
            [0],
        )

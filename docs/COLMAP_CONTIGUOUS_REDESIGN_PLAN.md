# COLMAP 连续窗口重设计与 VGGT 训练优化

## Context

上一轮 screen 已证明：在 `_coverage_limit` 选出的多样性 12/80 帧上，COLMAP sparse 的匹配图过于稀疏；incremental 在 4090 golden 仅注册 5/12，global 提升到 11/12 仍缺验证视图，playground 与 A100 80 图同样失败。根因假设是“多样性选帧降低了时间重叠”，而不是 mapper 单一问题。

已核对本轮实际数据：4090 golden 排序前 12 为 `00.png`–`11.png`，playground 前 12 为连续 timestamp/camera；A100 delivery_area/playground 各有 237/240 个四相机齐全 timestamp，delivery_area 前 20 个 timestamp 连续无缺帧。

本轮做两件事，均只做研究、不改生产默认：

1. 用**连续窗口**重设计 COLMAP 输入：从原始序列取连续帧，保持 `SIMPLE_RADIAL`、独立内参、BA、sparse-only、1600 px、80/12 帧上限，只把选帧从“多样性”改为“连续重叠”；COLMAP mapper 使用已观测能提升覆盖的 `global`。
2. 对原 VGGT FAST 路线继续 7000 步训练，并在同一连续窗口上与 `gsplat_packed=true`、`gsplat_train_workers=4` 的训练优化臂做非劣性/资源对照。

不降低任何既有门限；COLMAP 100 步不通过就停止该路线，不扫描窗口或参数。生产 FAST 仍为 `fast-vggt-v1`。

## Approach

### 1. 适配器支持批次内 frozen 清单与路由覆盖

改 `scripts/dual_gpu_route_study.py`，保持旧 fixtures 行为不变：

- `load_fixtures` 增加可选字段校验：
  - A100：`frozen_root` 可选、必须为已存在目录；缺省等价 `eth3d_root/ready`。
  - 4090：`frozen_root` 必须缺省，出现即 `ValueError`。
  - 两种设备都接受可选 `route_overrides`：对象，键必须属于 `ROUTES`，值必须是对象；否则 `ValueError`。
- `_a100_scene_assets` 只把 frozen 路径改为：
  ```python
  frozen_root = Path(str(fixtures.get("frozen_root") or (eth3d / "ready")))
  frozen_path = frozen_root / scene / "frozen.json"
  subset = (frozen.get("subsets") or {}).get("80")
  ```
  之后仍使用 `subsets["80"]` 的 selected/hashes/validation；批次内 `frozen.json` 的 `"80"` 就是连续窗口 subset，原 `eth3d/ready` 不改。缺 subset 时错误含场景和 `"80"`。`selected_source_origins` 仍要求覆盖 selected，不要求等于全部 origins。
- `build_spec` 把 `"overrides": {}` 改为：
  ```python
  "overrides": dict(fixtures.get("route_overrides", {}).get(route, {})),
  ```
  这样新批次可对 `fast-colmap-sparse-v1` 设 `{"colmap_mapper": "global"}`，旧 fixtures 不设时仍为空。
- 不新增 route ID；spec 的 route 仍是 `fast-colmap-sparse-v1`/`fast-vggt-v1`，报告称“连续窗口 COLMAP”。

### 2. 新脚本 `scripts/build_contiguous_fixtures.py`

CLI：

```bash
python scripts/build_contiguous_fixtures.py --config CONFIG.json --work-root "$WORK"
```

`CONFIG.json`：

```json
{
  "device": "4090",
  "source_commit": "<40-hex>",
  "scenes": {
    "golden-kitchen": {"source": "/root/autodl-tmp/rescene-mv4090/data/golden-kitchen/images", "views": 12, "validation": [0, 5, 11]},
    "playground": {"source": "/root/autodl-tmp/rescene-mv4090/data/playground/80", "views": 12, "validation": [0, 11]}
  }
}
```

A100 配置：

```json
{
  "device": "a100",
  "source_commit": "<40-hex>",
  "eth3d_root": "/home/loch/rescene-data/eth3d",
  "scenes": {
    "delivery_area": {"views": 80, "timestamps": 20, "validation": [0, 11, 22, 33, 44, 55, 66, 79]},
    "playground": {"views": 80, "timestamps": 20, "validation": [0, 11, 22, 33, 44, 55, 66, 79]}
  }
}
```

行为：

- 若 `$WORK/inputs/<scene>`、`$WORK/fixtures.json` 或 A100 的 `$WORK/fixtures/eth3d-ready/<scene>/frozen.json` 已存在，立即 `FileExistsError`，不覆盖。
- 4090：`discover_images(source)` 排序后取前 `views` 个，原文件名复制到 `$WORK/inputs/<scene>/`；`selected_sources` 为排序文件名，`source_sha256` 为复制文件 SHA-256；`validation.sources` 取配置。
- A100：
  - 强制 `views == 80`、`timestamps == 20`、`views == 4 * timestamps`、`len(validation) == 8`；不满足即 `ValueError`，避免写出与适配器 `subsets["80"]` 不一致的 manifest。
  - 读 `eth3d_root/ready/<scene>/frozen.json` 的 `source_root`；扫描 `images_rig_cam{4,5,6,7}_undistorted/*.png`，按文件名 stem 的 timestamp 分组；只保留四个相机齐全的 timestamp，按 timestamp 升序取前 `timestamps` 个（默认 `views//4`）。
  - 每个 origin 生成 canonical 名 `f"{int(timestamp):020d}_cam{camera:02d}.png"`（沿用 `freeze_manyview.stage_rig` 的 20 位零填充），origin 为 `{"camera": camera, "timestamp_ns": int(timestamp), "path": f"images_rig_cam{camera}_undistorted/{timestamp}.png"}`；复制 `source_root/origin["path"]` 到 `$WORK/inputs/<scene>/<canonical>`，计算 SHA-256；`selected_sources` 按 canonical 文件名排序。
  - 复制原 `frozen.json` 到 `$WORK/fixtures/eth3d-ready/<scene>/frozen.json`，把 `subsets["80"]` 替换为连续窗口的 `{"scene": "$WORK/inputs/<scene>", "scene_id": scene, "selected_sources": [...], "source_sha256": {...}, "validation": {"sources": [...]}, "frame_limit": len(selected)}`；同时更新 `validation_source_ids`；保留 `160`/`250` 原样，把新 origins 合并进 `selected_source_origins`（同名但不同 origin 即报错），不改原文件。这样 `evaluate_large_study.py` 仍按 `"80"` 的 `frame_limit` 校验，不需要改评测器。
- 写 `$WORK/fixtures.json`：
  - 4090：`device`、`source_commit`、`eth3d_root: null`、`route_overrides: {"fast-colmap-sparse-v1": {"colmap_mapper": "global"}}`、`scenes` 各含 `path`、`selected_sources`、`source_sha256`、`validation`。
  - A100：另加 `eth3d_root`、`frozen_root: "$WORK/fixtures/eth3d-ready"`；同样 `route_overrides`。
- 4090 golden 额外写训练对照；不新增 route ID，两个 spec 都从 `build_spec(..., route="fast-vggt-v1", steps=7000, stage="training-opt")` 生成后只改 `candidate_id`/`purpose`/`overrides`，`group.route` 仍为 `fast-vggt-v1`：
  - `$WORK/specs/training-opt/golden-kitchen-12-fast-vggt-v1-base-s42-7000.json`：`candidate_id` 设为 `golden-kitchen-12-fast-vggt-v1-base-s42-7000`，`fast_geometry_backend="vggt"`、`overrides={}`、`steps=7000`、同一连续 fixture/validation。
  - `$WORK/specs/training-opt/golden-kitchen-12-fast-vggt-v1-opt-s42-7000.json`：`candidate_id` 设为 `golden-kitchen-12-fast-vggt-v1-opt-s42-7000`，其余同上但 `overrides={"gsplat_packed": true, "gsplat_train_workers": 4}`。
  - `$WORK/plans/training-opt/wave-01.json`：base+opt 两条 entry；`$WORK/plans/training-opt/wave-opt-only.json`：仅 opt 一条 entry。两者 `profile="fast"`、`repeat=1`、`expected_write_bytes=5368709120`、`wall_estimate_seconds=2400`。
- 两个 spec 的 `environment_lock` 指向 `$WORK/archive/environment-lock.json`，`environment_lock_sha256` 由脚本读取并写入；`source_commit`、`selected_sources`、`source_sha256`、`validation.sources`、`frame_limit`、`seed=42`、`allow_missing_validation=false`、`retain_frozen_sources=true`、`keep_artifacts=true` 全部显式。

### 3. 新脚本 `scripts/summarize_vggt_training_opt.py`

CLI：

```bash
python scripts/summarize_vggt_training_opt.py \
  --baseline "$WORK/runs/<base>" --candidate "$WORK/runs/<opt>" \
  --work-root "$WORK" --out "$WORK/training-opt-gate.json"
```

- 读两 run 的 `metrics.json`，要求 `photometric_step == 6999`、`photometric_split == "val"`、`scene_id` 相同、PSNR/SSIM/LPIPS/`validation_registration_rate` 有限。
- 读 `$WORK/resources/<name>.json`，要求 `valid=true`、`gpu_samples>0`、`wall_seconds` 正有限、`peak_owned_gpu_mib_sampled` 正有限。
- 通过条件：候选 PSNR ≥ baseline−0.20 dB、SSIM ≥ baseline−0.01、LPIPS ≤ baseline+0.01、验证注册率 ≥ baseline−0.02；且 `candidate.wall_seconds <= baseline.wall_seconds` 或 `candidate.peak_owned_gpu_mib_sampled < baseline.peak_owned_gpu_mib_sampled`。
- 写 `{"passed": bool, "baseline": {...}, "candidate": {...}, "failures": [...]}`；`passed=false` 返回 1。

### 4. 测试

- `tests/test_build_contiguous_fixtures.py`（新）：
  - 4090 合成 6 图、views=4、validation=[0,3]：输出 4 文件、`selected_sources` 排序、SHA 匹配、validation 保留；第二次运行 `FileExistsError`。
  - A100 合成 `frozen.json` + `source_root` 下 4 相机 × 20 timestamp：views=80、timestamps=20、validation 8 个索引；新 manifest 的 `subsets["80"]` 有 80 origins、20 位零填充 canonical 名、`frame_limit=80`、新 `validation_source_ids`，原文件未改；views=8 或 timestamp 不足即 `ValueError`。
- `tests/test_dual_gpu_route_study.py`：
  - 自定义 `frozen_root` 的 A100 场景通过，且使用该 manifest `subsets["80"]` 的 selected/hashes/validation；缺 `"80"` 报错含场景和 key；缺省仍读 `eth3d_root/ready`。
  - `route_overrides` 进入 `build_spec["overrides"]`；旧 fixtures 仍为 `{}`；非法键/值报错。
- `tests/test_vggt_training_opt.py`（新）：合成 baseline/opt metrics/resources；非劣且 wall 更快通过；PSNR 低 0.21、step 非 6999、缺资源、候选更慢且峰值更高分别失败。
- 既有测试不得改门限或删除断言；只更新被新字段影响的构造。

### 5. 新批次与两机预检

- 提交上述代码并通过 `check.yml` 后，取新 commit12，批次 `dual-route-<UTC>-<commit12>`；两机使用同一 `git archive`，各自独立 `$WORK/root`，链接既有 runtime/cache/model，复用原研究 GPU 锁，新批次磁盘 ≥20 GiB，单 trial 预算 5 GiB。
- 每机只写一次 `$WORK/archive/environment-lock.json`（`a100_large_study.py --write-environment-lock`），记录实际依赖/驱动/模型身份；不覆盖既有锁。
- 写 `$WORK/fixtures-config.json`（内容按上面 schema），运行构建器；核对 `fixtures.json`、inputs 数量、SHA、A100 批次内 `frozen.json` 的 `subsets["80"]` 和 origins。
- 对每个 spec 运行 `route_experiments_v3.py <spec> --preflight`；同组两臂的完整 `selection` 必须逐字节相同，train/val 无交集，validation ID 等于配置，`selected_sources` 全覆盖。预检失败即停，不启动 GPU。

### 6. 4090 screen（100 步）

- 用适配器 `plan` 生成 screen wave（4 条：两场景 × COLMAP/VGGT），逐条预检，`flock` 既有锁，`supervise_route_experiments.py "$WAVE" --locked --deadline-epoch "$DEADLINE"`。
- 期望：COLMAP 两场景 `trial_validation.valid=true`、validation 3/3 与 2/2 均有 sparse+render、无 degradation/OOM、PLY/SPZ 可重载且点数一致；VGGT 100 若 valid 则作同机对照，若失败只记录、不补数。
- 跑 `dual_gpu_route_study.py --stage screen --action gate`；COLMAP 未通过则停止 COLMAP 线，不重跑、不换窗口、不降门限。

### 7. 4090 7000 与 VGGT 训练优化

- 若 screen gate 通过：`plan` 生成 7000 配对，预检、supervisor、gate；沿用既有质量/注册/耗时/22 GiB 门限，VGGT 为同机同 fixture 参考。
- 无论 COLMAP 是否通过，只要 4090 golden 的 VGGT 100 valid 就继续训练优化对照。若 `$WORK/runs/golden-kitchen-12-fast-vggt-v1-s42-7000` 已存在、`trial_validation.valid=true` 且 `metrics.photometric_step==6999`，直接把它作为 baseline，运行 `plans/training-opt/wave-opt-only.json`（只补 opt）；否则运行 `plans/training-opt/wave-01.json` 的 base+opt。两种路径都随后运行：
  ```bash
  python scripts/summarize_vggt_training_opt.py \
    --baseline "$BASE_RUN" --candidate "$OPT_RUN" \
    --work-root "$WORK" --out "$WORK/training-opt-gate.json"
  ```
- 训练优化不改变几何输入/validation/门限；若质量非劣且 wall 更快或峰值更低，记录为“可采用的训练优化”；否则保留原训练设置。失败不阻塞 COLMAP 结论，但必须写入报告。训练优化只在 4090 golden 做，A100 不跑 opt，避免把 4090 资源结论外推。

### 8. A100 screen 与 7000

- A100 独立运行 screen（两场景 × COLMAP/VGGT，100 步），不依赖 4090 结果；门限 8/8 validation、无 degradation/OOM、37 GiB。
- 若 A100 screen 通过：运行 7000 配对；每个可用 7000 run 先执行：
  ```bash
  python scripts/evaluate_large_study.py --run "$RUN" --scene "$SCENE" \
    --reference "$ETH3D/reference" --frozen-root "$WORK/fixtures/eth3d-ready" \
    --evaluator "$ROOT/third_party/multi-view-evaluation/build/ETH3DMultiViewEvaluation" --threshold 0.02
  ```
  再跑 `gate`；官方 F1/pose/ATE 门限沿用既有实现，候选与 VGGT 同 fixture、同 sparse-only 最终 Gaussian PLY；不得用 proxy 或历史 dense 结果。
- 任一设备/场景失败只记录该格，不跨设备补数；没有恢复案例就不进入 confirm，不扩大生产暴露。

### 9. 记录与 TODO

- 每阶段开始/结束更新 `todo`：screen、7000、官方评测、gate、训练对照分别标记；失败保留为失败，不删。
- 结果写入 `docs/DUAL_GPU_ROUTE_STUDY.md` 新小节：批次/commit/archive/lock/fixtures SHA、两机逐 trial 结果、gate JSON、training-opt gate、未运行项；明确 100 步不作质量结论，连续窗口实验不是生产证据。
- 不改 `VERSION`、API/Web/客户端/生产 Worker/OSS；生产 5090 关机，不接入。

## Critical files & anchors

- `scripts/dual_gpu_route_study.py`：`load_fixtures`、`_a100_scene_assets`、`build_spec`；只加 `frozen_root`/`route_overrides`，默认行为不变。
- `scripts/build_contiguous_fixtures.py`（新）：连续窗口、A100 canonical origin、批次内 frozen manifest、training-opt specs。
- `scripts/summarize_vggt_training_opt.py`（新）：base/opt 质量与资源门禁。
- `tests/test_dual_gpu_route_study.py`、`tests/test_build_contiguous_fixtures.py`、`tests/test_vggt_training_opt.py`：上述行为的消费端测试。
- `docs/DUAL_GPU_ROUTE_STUDY.md`：本轮 evidence ledger 追加位置。

## Verification

代码检查（仓库根，Python 3.11 ReScene 环境）：

```bash
python -m pytest -q tests/test_dual_gpu_route_study.py tests/test_build_contiguous_fixtures.py tests/test_vggt_training_opt.py
python -m ruff check scripts/dual_gpu_route_study.py scripts/build_contiguous_fixtures.py scripts/summarize_vggt_training_opt.py tests/test_dual_gpu_route_study.py tests/test_build_contiguous_fixtures.py tests/test_vggt_training_opt.py
python -m ruff format --check scripts/dual_gpu_route_study.py scripts/build_contiguous_fixtures.py scripts/summarize_vggt_training_opt.py tests/test_dual_gpu_route_study.py tests/test_build_contiguous_fixtures.py tests/test_vggt_training_opt.py
```

构建器在本机的合成测试必须真正验证“第一次写、第二次拒绝覆盖、A100 subset/origin 合并、原文件不变”。

实验检查：

- 4090 screen 期望：COLMAP 连续窗口在 golden 注册 3/3 验证、playground 2/2 验证且 `trial_validation.valid=true`；若仍缺任一验证视图，`gate` 必须失败并停止。
- 4090 7000 期望：候选 PSNR/SSIM/LPIPS/注册率在既有非劣阈值内，total/wall ≤1.15× VGGT，峰值 ≤22 GiB；否则失败。
- VGGT 训练对照期望：`summarize_vggt_training_opt.py` 返回 0 仅当质量非劣且 wall 更快或峰值更低；否则返回 1 并保留原设置。
- A100 screen 期望：8/8 验证；7000 的官方 F1/pose/ATE 门限通过；否则失败。
- 所有 gate JSON、run logs、resources、environment lock、fixtures SHA 保留；不重跑失败 spec，不改 deadline。

## Assumptions & contingencies

- 连续窗口固定取排序后的前 N 个（4090）或前 20 个完整 timestamp（A100）；**不尝试其他窗口**，失败即记录负结果。
- COLMAP 使用 `global` mapper，依据上一轮 golden 5/12→11/12 的正向观测；不设 incremental 回退。若 global 产生多个 reconstruction，仍按既有 largest-model 行为，gate 失败就停止。
- 4090 golden VGGT 100 若 invalid，则训练优化对照不运行，只记录 COLMAP 结果；不借历史数值补。训练优化仅 4090 golden，A100 只做官方几何门禁，不外推资源结论。
- 任一设备/场景失败不跨设备补数；没有“旧 FAST 真实失败、候选通过”的恢复案例就不进入 confirm。
- 30 小时绝对截止从新批次统一 start UTC 起算，不中途重置；超时/主机不可达记为 blocked，不重启失败试次。
- 生产 5090 关机、无隔离 staging；本轮不部署、不改生产默认、不接生产 API/Worker。

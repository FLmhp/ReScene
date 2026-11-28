# A100 大数据集训练报告（ETH3D low-res many-view）

状态：进行中。本文件在 A 的 14 条基线与 B 的 MV-DUSt3R+ 对照完成后补全结果表；已验证的
环境、数据与流程先记录在此，避免只保留在会话里。

## 1. 提交与设备

| 项 | 值 |
|---|---|
| 源码提交 | `519a7dc7fa`（分支 `codex/a100-large-study`，基于 `b979710` 0.6.1） |
| 设备 | NVIDIA A100-PCIE-40GB（40960 MiB），16 vCPU，`/home/loch` 剩余约 114 GB |
| 驱动 / CUDA runtime | 580.178.04 / CUDA 13.0 |
| Python / torch / torchvision | 3.11.17 / 2.12.0+cu130 / 0.27.0+cu130 |
| pycolmap / gsplat / spz / plyfile | 4.2.1 / 1.6.0 / 1.1.0 / 1.1.5 |
| numpy / scipy / Pillow | 1.26.4 / 1.17.1 / 13.0.0 |
| 环境中立性 | `rescene.pipeline._environment()` 写入归档 `environment-lock.json`，逐 trial 校验 SHA-256 |

源码以 `git archive` 快照解压到 `/home/loch/rescene-stage-b979710`，`.venv`、`.cache`、
`third_party`、`.tools`、`.compat`、`data` 软链到既有 `/home/loch/ReScene`，旧代码与旧
`.venv` 未被覆盖。`plyfile` 补装进共享 `.venv`，`numpy` 保持 1.26.4（`vggt` 与 `rescene`
均要求 `<2`）。

## 2. 数据来源与完整性

原始数据从 `https://eth3d.ethz.ch/data` 下载，逐档 SHA-256 由
`configs/datasets/eth3d-rig-archives.json` 固定：

| 归档 | 字节 | 状态 |
|---|---:|---|
| `delivery_area_rig_undistorted.7z` | 278,900,786 | 待补 |
| `playground_rig_undistorted.7z` | 318,777,128 | 待补 |
| `terrains_rig_undistorted.7z` | 204,637,046 | 待补 |
| `forest_rig_undistorted.7z` | 450,703,000 | 待补 |
| `delivery_area_rig_scan_eval.7z` | 36,142,207 | 已验证 SHA-256 |
| `playground_rig_scan_eval.7z` | 54,062,090 | 待补 |
| `terrains_rig_scan_eval.7z` | 25,424,754 | 待补 |
| `forest_rig_scan_eval.7z` | 75,000,000 | 待补 |

传输实测（会话内）：工作站→A100 上行约 5–30 KB/s，`eth3d.ethz.ch` 单连接约 11 KB/s，
16 路 Range 并发约 200–270 KB/s。因此放弃上传 785 MB 预打包子集，改为在 A100 上用
`scripts/a100_fetch_eth3d.py` 并发下载并校验原始归档，再用
`scripts/a100_stage_data.py` 解压并调用 `scripts/freeze_manyview.py --eth3d-rig` 生成
80/160/250 子集。子集因此在 A100 上重新冻结，`source_sha256` 以现场
`ready/<scene>/frozen.json` 为准（与原工作站子集不逐字节对应，属计划允许的替代路径）。

## 3. A：四场景基线

矩阵（14 条，seed 42）：delivery_area / playground 各 FAST 80、BALANCED 80、QUALITY
160、QUALITY 250；terrains / forest 各 FAST 80、BALANCED 80、QUALITY 250。QUALITY 统一
`colmap_mvs_iterations=3`，与 5090 质量研究一致；`keep_artifacts=false`。

结果表待补（`summary-baseline.md` 生成后粘贴）。

## 4. A：三条候选与门禁

| candidate | 场景/尺寸 | overrides | 目标 |
|---|---|---|---|
| `fast-depth15` | delivery_area/playground 80 | `vggt_depth_confidence=1.5` | 更稀疏点云下 FAST 是否可接受 |
| `balanced-track64k` | delivery_area/playground 80 | `vggt_track_observation_limit=65536` | 提高跨场景注册 |
| `quality-global` | delivery_area/playground 250 | `colmap_mapper=global` + 复用基线 `database.db` | 减少增量漂移/耗时 |

门禁：PSNR 下降 ≤0.15 dB（`balanced-track64k` ≤0.20），SSIM 下降 ≤0.01，LPIPS 上升
≤0.01，注册率下降 ≤0.01，显存峰值 ≤37 GB；速度门禁按候选分别取 0.85/0.85 或 BA 峰值
0.90/0.90 且 `mapping_seconds` 0.80。官方 F1 仅在两个开发场景、且参考资产可用时作为门禁；
参考缺失时记 `point_fscore unavailable` 而不伪造。

结果表待补。

## 5. B：MV-DUSt3R+ 可行性

- 权重：`Zhenggang/MV-DUSt3R` 的 `checkpoints/MVDp_s2.pth`，7,938,711,245 字节，
  SHA-256 `418118dc4c01d18c7420dff6e911b4a4b874dbd244b99f1f5cbd0005f96de97b`，
  经 `hf-mirror.com` → Xet bridge 16 路并发下载（实测 2.5 MB/s，单流 108 KB/s）。
- 仓库：`facebookresearch/mvdust3r` 固定 `5322fcf3acfaad695d4aba1a44563c3a1c8f8979`。
- 桥接：`scripts/mvdust3r_infer.py` 把 `inference_mv` 的
  `pred1['pts3d']` / `pred2s[i]['pts3d_in_other_view']` 与每帧 `conf` 转成 NPZ，
  显式记录 `(crop_left, crop_top, W2, H2, W1, H1)` 以把 224 中心裁剪的像素与内参映射回
  原图；`cam_from_world[0]` 为单位位姿、世界系为第一帧相机系。
- 对比：`scripts/mvdust3r_experiment.py` 用同一份预处理图像与 train/val 划分，仅替换几何
  后端，训练步数相同，产出 VGGT vs MV 的 PSNR/SSIM/LPIPS、注册数、耗时与显存。

结果待补；若环境或时间不满足，本节记录为 blocked 并给出实测证据。

## 6. 未评估与限制

- 503/5090 历史结果与本次 A100 实测分开标注，不混用。
- 官方 F1 依赖 `third_party/multi-view-evaluation/build/ETH3DMultiViewEvaluation`
  与 `rig_scan_eval/scan_alignment.mlp`；缺失时写 `available=false`。
- 默认 `ProfileConfig` 未被修改；晋级建议只在门禁通过后写入结论。

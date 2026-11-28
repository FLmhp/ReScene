# A100 大数据集训练报告（ETH3D low-res many-view）

状态：进行中（2026-11-28，UTC+8）。本文件在 A 的 14 条基线与 B 的 MV-DUSt3R+ 对照
完成后补全结果表；已验证的环境、数据、流程与阻塞证据先记录在此，避免只保留在会话里。
所有数字均来自 A100 实跑产物，历史（503/5090）结果单独标注。

## 1. 提交与设备

| 项 | 值 |
|---|---|
| 源码提交 | A100 树来自 `519a7dc7fa` 快照（并含本轮 `a100_stage_data.py` 解压校验修复，后提交为 `c33969b37d`）；分支 `codex/a100-large-study`，基于 `b979710` 0.6.1 |
| 设备 | NVIDIA A100-PCIE-40GB（40960 MiB），16 vCPU，`/home/loch` 剩余约 114 GB |
| 驱动 / CUDA runtime | 580.178.04 / CUDA 13.0 |
| Python / torch / torchvision | 3.11.17 / 2.12.0+cu130 / 0.27.0+cu130 |
| pycolmap / gsplat / spz / plyfile | 4.2.1 / 1.6.0 / 1.1.0 / 1.1.5（实测 `numpy 2.4.6`、`setuptools 81.0.0`） |
| numpy / scipy / Pillow | 2.4.6 / 1.17.1 / 13.0.0 |
| 环境中立性 | `rescene.pipeline._environment()` 写入归档 `environment-lock.json`，逐 trial 校验 SHA-256 |

环境偏差说明：`third_party/vggt` 的 `requirements.txt` 声明 `numpy<2`，A100 上实际为
`numpy 2.4.6`；`terrains` BALANCED 在该环境下完成 20,000 步训练、spz 导出与官方评估，
说明本仓库用到的路径可用，但跨主机（5090 用 1.26.4）比较需按“历史/本轮分开”口径处理。

源码以 `git archive` 快照解压到 `/home/loch/rescene-stage-b979710`，`.venv`、`.cache`、
`third_party`、`.tools`、`.compat`、`data` 软链到既有 `/home/loch/ReScene`，旧代码与旧
`.venv` 未被覆盖；`plyfile`、`numpy` 的实际版本以上表实测为准。

代码一致性核对（本轮实录）：`scripts/a100_stage_data.py`、`a100_large_study.py`、
`evaluate_large_study.py`、`supervise_route_experiments.py`、`a100_fetch_eth3d.py`
在 A100 树与分支 HEAD 内容一致（去掉 CRLF 后 SHA-256 相同；`a100_stage_data.py`
仅行尾为 CRLF）。该核对在续传与 F1 修复（`21d9ac4adf`）上传 A100 后重跑一次，
五个文件仍逐字节一致，因此队列后续步骤执行的正是已提交的代码。

## 2. 数据来源与完整性

原始数据从 `https://eth3d.ethz.ch/data` 下载，逐档 SHA-256 由
`configs/datasets/eth3d-rig-archives.json` 固定：

| 归档 | 字节 | 状态 |
|---|---:|---|
| `delivery_area_rig_undistorted.7z` | 278,900,786 | 已验证 SHA-256 |
| `playground_rig_undistorted.7z` | 318,777,128 | 已验证 SHA-256 |
| `terrains_rig_undistorted.7z` | 204,637,046 | 已验证 SHA-256 |
| `forest_rig_undistorted.7z` | 450,656,022 | 已验证 SHA-256 |
| `delivery_area_rig_scan_eval.7z` | 36,142,207 | 已验证 SHA-256 |
| `playground_rig_scan_eval.7z` | 54,062,090 | 已验证 SHA-256 |
| `terrains_rig_scan_eval.7z` | 25,424,754 | 已验证 SHA-256 |
| `forest_rig_scan_eval.7z` | 75,049,790 | 已验证 SHA-256 |

传输实测（会话内）：工作站→A100 上行约 5–30 KB/s，`eth3d.ethz.ch` 单连接约 11 KB/s，
16 路 Range 并发约 200–270 KB/s（主下载持续约 55–140 KB/s，服务端限速波动大）；为缩短
staging 等待，另起第二个 16 路下载器并行预取 playground / forest 的 undistorted 归档，
完成后原子移动到 `archives/`，主下载器遇到已存在的完整文件会记 `cached`。主下载进程在 22:01 起跑后曾静默退出（日志仅剩首行，无 traceback），部分归档已落地；
随后改为 `fetch_loop.sh` 守护重试（每次退避 20 s、已完成的归档直接跳过、`.parts` 断点续传），
delivery_area / playground / forest 三条关键归档由两个 24 路实例并行拉取，完成即原子移入
`archives/`。8 个归档于 2026-11-29 00:10（CST）全部落盘并逐一通过 SHA-256 校验，
`stage_all.sh` 依次解压并冻结 delivery_area / playground / forest / terrains。
因此放弃上传 785 MB 预打包子集，改为在 A100 上用
`scripts/a100_fetch_eth3d.py` 并发下载并校验原始归档，再用
`scripts/a100_stage_data.py` 解压并调用 `scripts/freeze_manyview.py --eth3d-rig` 生成
80/160/250 子集。子集因此在 A100 上重新冻结，`source_sha256` 以现场
`ready/<scene>/frozen.json` 为准（与原工作站子集不逐字节对应，属计划允许的替代路径）。

冻结子集（`ready/<scene>/frozen.json`，A100 端重新生成）：

| 场景 | 源帧（4 相机） | eligible | 子集 | 验证视角 |
|---|---:|---:|---|---:|
| delivery_area | 948 | 493 | 80 / 160 / 250 | 8 |
| playground | 960 | 636 | 80 / 160 / 250 | 8 |
| terrains | 660 | 322 | 80 / 160 / 250 | 8 |
| forest | 1028 | 566 | 80 / 160 / 250 | 8 |

## 3. A：四场景基线

```mermaid
flowchart LR
  A["ETH3D 归档 ×8<br/>SHA-256 固定"] --> B["a100_stage_data<br/>解压 · 冻结 80/160/250 · 参考软链"]
  B --> C["check-data<br/>字节数 · 软链 · 评估器"]
  C --> D["plan<br/>14 条试次"]
  D --> E["run<br/>VGGT: SIFT → BA → gsplat"]
  E --> F["evaluate<br/>官方位姿 / QUALITY 加 dense F1"]
  F --> G["summarize → 门禁 → 候选"]
```



矩阵（14 条，seed 42）：delivery_area / playground 各 FAST 80、BALANCED 80、QUALITY
160、QUALITY 250；terrains / forest 各 FAST 80、BALANCED 80、QUALITY 250。QUALITY 统一
`colmap_mvs_iterations=3`，与 5090 质量研究一致；`keep_artifacts=false`。

### 3.1 A100 实跑进度（2026-11-28 起）

工具链已逐环验证，基线矩阵仍在采集：

| 环节 | 证据 |
|---|---|
| 归档下载 | 16 路并行 range + 逐块 SHA-256；`terrains`/`forest`/`playground` 的 scan_eval 与 `terrains` undistorted 已完成 |
| staging | `terrains` 15.6 s：解压 4.4 s + 0.8 s、冻结 10.3 s（322 帧 eligible，80/160/250 子集，8 验证视角）、参考模型链接 |
| GPU 冒烟 | `terrains` FAST 80 帧 100 步：`photometric_step=99`、`spz=1.17 MB`、`total_seconds=48.1`、geometry 峰值 19,422 MiB |
| 官方评估 | 两个冒烟试次均 `available=true`、`point_metric_method=eth3d_official`（`point_fscore` 有值） |

冒烟试次 `valid=false`，原因 `frozen_views_missing`：FAST（无 BA）的 VGGT 稀疏点只覆盖
15/80 帧，8 个冻结验证视角仅 1 个有点（`validation_registration_rate=0.125`）；同一场景
BALANCED（含 BA）为 8/8。`vggt_query_coverage` 被 `ProfileConfig` 归为 BA 专属，
FAST 不能直接启用，因此 **FAST 臂在 80 帧 rig 序列上无法满足冻结验证门禁**，其失败按
`trial_failure=frozen_views_missing` 记录并继续队列，不作为环境问题。

#### 已完成试次

| 场景 | 路由 | 帧 | valid | PSNR | SSIM | LPIPS | 注册率 | 验证注册率 | 用时 s | 峰值 MiB | F1（0.02 m） | ATE | 旋转误差 ° |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| terrains | BALANCED | 80 | true | 23.449 | 0.8573 | 0.2351 | 1.00 | 1.00 | 520.7 | 28,018 | 0.0086 | 0.1009 | 20.14 |
| terrains | FAST | 80 | false | (20.967) | (0.7603) | (0.3798) | 1.00 | 0.125 | 184.6 | 1,080 | — | — | — |
| terrains | QUALITY | 250 | true | 21.148 | 0.8798 | 0.2680 | 1.00 | 1.00 | 3249.4 | 1,504 | —（评估待跑） | — | — |
| delivery_area | BALANCED | 80 | true | 22.119 | 0.8312 | 0.2713 | 1.00 | 1.00 | 496.1 | 1,937 | —（评估待跑） | — | — |
| delivery_area | QUALITY | 160 | true | 17.929 | 0.7602 | 0.5293 | 0.99 | 1.00 | 2087.5 | 750 | —（评估待跑） | — | — |
| delivery_area | FAST | 80 | false | (22.061) | (0.8684) | (0.2593) | 1.00 | 1.00 | 280.5 | 1,250 | — | — | — |

`terrains` BALANCED 明细：`photometric_step=19999`、`training_seconds=463`、`gaussian_count=1,083,548`、
`ply=255.7 MB`、`spz=19.2 MB`、`reprojection_error=0.64 px`、`degraded=null`；官方评估
`point_accuracy=0.0049`、`point_completeness=0.0356`（点云来自 gsplat 最终 PLY，未做 dense MVS）。
该 F1 记录另存为 `evaluation/official-f1-gsplat.json`，因为批量 `--evaluate` 对非 QUALITY
路由统一使用 `--pose-only`（QUALITY 才用 dense 点云做官方 F1）。

`terrains` FAST 完成了 7,000 步训练并写出 `metrics.json`（PSNR 20.967、SSIM 0.760、
LPIPS 0.380、184.6 s、峰值 1,080 MiB），但**冻结视角校验不通过**：8 个验证视角中 7 个缺少
稀疏支撑（`trial_failure.missing_sparse_support`），因此没有 `trial_validation.json`、
不计入有效试次；它的 photometric 数值同样来自稀疏覆盖不足的模型，不能与 BALANCED 比较。

`delivery_area` FAST 是另一种失败路径：FAST 首轮（`vggt_query_frames=8`、无 BA）的稀疏
重建为空点集，流程按设计回退到带 BA 的配置（`degradation.json` 记 `reason=empty_sparse`，
`config.use_bundle_adjustment=true`），回退后得到 80 相机 / 25,157 点的模型；但驱动把
“出现过降级”的试次记为失败（`trial_failure={"reason":"degraded"}`），不进入训练与门禁。
两种失败模式合起来说明：**FAST（7k 步、8 个 query 帧、无 BA）在 4 相机 rig 序列上不可用**，
既有稀疏支撑不足，也有空重建，不能只按“验证视角缺失”一种口径解释。

`delivery_area` QUALITY 160 明显偏低（PSNR 17.929、LPIPS 0.529），原因在点云而不是训练：
COLMAP 稀疏模型只有 **11,391** 点（`terrains` 250 为 33,331），dense MVS 因此只融合出
`dense_point_count=69,522`（对比 terrains 250 的 1,799,552），
gsplat 由 69k 点初始化、最终 458,019 个 gaussian，覆盖不足；逐视角 PSNR 为
25.6/19.9/17.0/18.7/19.1/14.9/10.8/17.4 dB，最差视角 10.8 dB。另外每个子集尺寸有
**自己的 8 个验证视角**，因此 160 帧与 80 帧的 PSNR 不能直接横比，只能同尺寸内比较。

`delivery_area` 两条 80 帧试次的差异（BALANCED 22.119/0.8312，FAST 回退后 22.061/0.8684）说明：
FAST 行的括号数值来自“空稀疏 → 回退 BA”的降级路径（`gaussian_count=768,712`、
`reprojection_error=1.11 px`），不能当作 FAST 路线的成绩与 BALANCED 比较；表中保留数值只为
记录降级路径确实跑通，门禁不采用。

`terrains` QUALITY 250 明细：注册 250/250、验证 8/8，`mapping=385 s`、`bundle_adjustment=31 s`、
`patchmatch=2347 s`、`fusion=20 s`、`meshing=7 s`、`training=436 s`（合计 3249 s，54 min）；
`gaussian_count=929,514`、`ply=219.4 MB`、`spz=15.9 MB`、`dense_point_count=1,799,552`、
`reprojection_error=0.69 px`。官方评估：`pose_ate=0.092`、`pose_rotation_error=9.23°`（均优于
80 帧 BALANCED 的 0.101 / 20.14°），但 `point_fscore=0.00043`（accuracy 0.00024、
completeness 0.0021）。逐视角 PSNR 离散度很大（11.5–26.7 dB），说明个别视角被遮挡或
错配主导了均值；这是密集化后 photometric 均值低于 80 帧 BALANCED（23.449）的直观原因，
在把 QUALITY 当作“更高质量”之前需要按视角检查，不能只看均值。

队列：`terrains` 三条试次已全部落地，其余基线由 `/home/loch/orchestrate.sh` 按场景分批
执行（每场景内 FAST → BALANCED → QUALITY，先出比较相关的数据；计划写
`plans/<scene>-baselines.json`）。`delivery_area` 的四条基线于 00:11（CST）开跑，
进度看 `/home/loch/orchestrate.log` 与 `runs/plan-status/`，产物写入
`runs/summary-baselines.json`、`runs/evaluation/official.json`。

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

`fast-depth15` 的门禁在 rig 数据上**结构性不可判定**：`gate()` 先看基线是否
`valid`，而 FAST 80 基线实测已分别得到 `degraded`（`delivery_area`）与
`frozen_views_missing`（`terrains`），`playground` 的 FAST 试次尚未执行、按同样口径预期
无效，因此该候选只可能得到 `baseline_unusable`。这不按“候选失败”记账，
而是按数据集的结论记账：**FAST 路线在 4 相机 rig 序列上没有可用基线**，能给出判定的只剩
`balanced-track64k` 与 `quality-global` 两条。候选试次仍会执行并留下 metrics，便于将来在
非 rig 数据上复核。

三条候选的 overrides 已用 `ProfileConfig.with_overrides` 逐条校验（值原样保留：
`vggt_depth_confidence=1.5`、`vggt_track_observation_limit=65536`、
`colmap_mapper=global` + `colmap_mvs_iterations=3`），配置层不会在开跑前拒绝。

`quality-global` 的“复用基线匹配库”前置条件已在真实基线上验证：`prepare_matching_db
("terrains", 250)` 把 142,815,232 B 的 `database.db` 复制到
`<archive>/matching/terrains-250.db` 并校验 SHA-256，第二次调用命中缓存直接返回；
基线缺库或 `trial_validation` 无效时按场景跳过而不是整批失败。

结果表待补。

## 5. B：MV-DUSt3R+ 可行性

- 权重：`Zhenggang/MV-DUSt3R` 的 `checkpoints/MVDp_s2.pth`，7,938,711,245 字节，
  SHA-256 `418118dc4c01d18c7420dff6e911b4a4b874dbd244b99f1f5cbd0005f96de97b`，
  从 `hf-mirror.com`（→ Xet bridge）拉取：`huggingface.co` 8 路探针 2.5 MB/s，
  该镜像 8 路探针 439 KB/s，但 16 路分块作业持续速率跌到约 1 KB/s 并反复断连。
- 仓库：`facebookresearch/mvdust3r` 固定 `5322fcf3acfaad695d4aba1a44563c3a1c8f8979`。
- 桥接：`scripts/mvdust3r_infer.py` 把 `inference_mv` 的
  `pred1['pts3d']` / `pred2s[i]['pts3d_in_other_view']` 与每帧 `conf` 转成 NPZ，
  显式记录 `(crop_left, crop_top, W2, H2, W1, H1)` 以把 224 中心裁剪的像素与内参映射回
  原图；`cam_from_world[0]` 为单位位姿、世界系为第一帧相机系。
- 对比：`scripts/mvdust3r_experiment.py` 用同一份预处理图像与 train/val 划分，仅替换几何
  后端，训练步数相同，产出 VGGT vs MV 的 PSNR/SSIM/LPIPS、注册数、耗时与显存。

**结论：blocked（本轮未执行）**，阻塞证据：

1. 权重：`MVDp_s2.pth`（7,938,711,245 B）经 `hf-mirror.com` 分块拉取时，8 路探针可到
   439 KB/s，但实际分块作业持续速率跌至约 1 KB/s，并反复出现 `curl: (56) Recv failure`
   连接重置；7.9 GB 在本轮时间窗内不可完成。manifest 与 SHA-256 已固定
   （`configs/datasets/mvdust3r-weights.json`），下载器支持断点续跑。
2. 环境：`pytorch3d 0.7.8` 的扩展编译失败，`p3d-build.log` 原文为
   “detected CUDA version (13.4) mismatches the version used to compile PyTorch (12.4)”。
   训练用 `.venv` 实测 `torch 2.12.0+cu130`，说明编译期 import 到的是另一个 cu124 的
   torch（解释器/路径遮蔽），本轮未定位到具体来源；`FORCE_CUDA=0` 重试仍在同一检查处退出。
3. 桥接与对照脚本已就绪并通过静态检查：`scripts/mvdust3r_infer.py`（含 224 中心裁剪
   的像素/内参回映）与 `scripts/mvdust3r_experiment.py`；待 GPU 环境与权重可用后可直接开跑。

## 6. 未评估与限制

- `ba_ratio` 豁免（几何峰值降到基线 0.90 以下即可放宽耗时门禁）依赖同一设备级采样
  （`resources.phase_gpu.geometry.peak_owned_mib`，`delivery_area` 基线记 28,018 MiB），
  在共享卡上比值恒 ≈1，该豁免实际不会生效；候选的耗时门禁因此等价于
  `total_seconds` 比值 ≤0.85/0.90。已在真实记录上验证门禁行为：把 FAST 记录当候选得到
  `candidate_unusable`，与 §3.1 的“FAST 无可用基线”一致。
- 显存口径：supervisor 的 `peak_owned_gpu_mib_sampled` 在本机是**设备级**占用
  （`delivery_area` 两条 80 帧试次分别记录 36,538 / 28,018 MiB，而训练器自报
  `peak_vram_mb` 为 1,250 / 1,937 MiB），不能当作单试次显存。门禁与汇总改用训练器的
  每进程峰值，采样值只作记录。
- `CHANGELOG.md` 与 `VERSION` 未改动：本批改动是实验工具与文档，不涉及用户可见契约，
  也无发布动作；若后续把驱动/下载器纳入常规发布，再按 `scripts/bump-version.mjs` 走版本流程。
- 503/5090 历史结果与本次 A100 实测分开标注，不混用。
- 官方 F1 依赖 `third_party/multi-view-evaluation/build/ETH3DMultiViewEvaluation`
  与 `rig_scan_eval/scan_alignment.mlp`；缺失时写 `available=false`。
- 默认 `ProfileConfig` 未被修改；晋级建议只在门禁通过后写入结论。
- FAST 臂在 rig 场景上的验证门禁不可满足，候选对比只在 BALANCED / QUALITY 两个方向上有效。
- **官方 F1 的阈值低于本轮的位姿精度**：`max_correspondence_distance=0.02 m`，而
  `terrains` 的 `pose_ate` 为 0.09–0.10 m，sim3 对齐残差已经把点云推出 2 cm 阈值之外，
  所以 F1 只有 0.0004（QUALITY 250）与 0.0086（BALANCED 80）这种量级，**主要反映对齐误差
  而非几何质量**。本轮把 F1 当作弱信号记录；若要用于门禁，需要放宽阈值或先做点云级配准，
  这属于口径变更，未擅自执行。
- rig 序列上的位姿误差偏大：`terrains` BALANCED 与 ETH3D 参考模型 sim3 对齐后
  `pose_ate=0.101`、`pose_rotation_error=20.14°`。4 相机 rig 的刚体相对位姿未在 VGGT 中约束，
  逐帧自由位姿的旋转残差因此显著；该数字只作观测记录，不作质量结论。
- 本轮 A100 上 `pytorch3d 0.7.8` 的扩展编译失败（编译期检到的 PyTorch 为 cu124，
  训练 venv 为 `2.12.0+cu130`；`p3d-build.log` 原文已保留），未再尝试 CPU-only 构建；
  B 的 `MVDp_s2.pth`（7.9 GB）分块下载持续速率跌至约 1 KB/s 并频繁 `curl: (56)` 连接重置，
  因此 **B 记为 blocked**，保留 `p3d-build.log` 与 `weights-fetch.log` 作为证据。

## 7. 复现步骤（A100，`/home/loch`）

环境：`git archive` 快照解压到 `/home/loch/rescene-stage-<sha>`，Python 3.11 虚拟环境；
`third_party/vggt`、`.cache`、`.compat` 软链到既有 `/home/loch/ReScene`。

```bash
# 1) 下载原始归档（Range 并发 + 逐档 SHA-256；中断后重跑即断点续传）
.venv/bin/python scripts/a100_fetch_eth3d.py \
  --output /home/loch/rescene-data/eth3d/archives \
  --manifest /home/loch/eth3d-rig-archives.json --workers 24 --chunks 64

# 2) 解压 + 冻结 80/160/250 子集 + 参考模型软链（幂等，可反复执行）
.venv/bin/python scripts/a100_stage_data.py \
  --eth3d-root /home/loch/rescene-data/eth3d --sizes 80 160 250

# 3) 环境锁与预检（字节数、软链、官方评估二进制）
.venv/bin/python scripts/a100_large_study.py --write-environment-lock
.venv/bin/python scripts/a100_large_study.py --check-data
.venv/bin/python scripts/a100_large_study.py --preflight

# 4) 基线：生成计划 -> 串行执行 -> 官方评估 -> 汇总
.venv/bin/python scripts/a100_large_study.py --plan baselines
.venv/bin/python scripts/a100_large_study.py --run \
  "$RESCENE_DELIVERY_ROOT/plans/baselines.json" --deadline-hours 30
.venv/bin/python scripts/a100_large_study.py --evaluate --stage baseline
.venv/bin/python scripts/a100_large_study.py --summarize --stage baseline

# 5) 候选（仅在基线可用后）
.venv/bin/python scripts/a100_large_study.py --plan candidates
.venv/bin/python scripts/a100_large_study.py --run \
  "$RESCENE_DELIVERY_ROOT/plans/candidates.json" --deadline-hours 10
.venv/bin/python scripts/a100_large_study.py --evaluate --stage candidate
.venv/bin/python scripts/a100_large_study.py --summarize --stage candidate
.venv/bin/python scripts/a100_large_study.py --plan confirm   # 只对通过门禁的候选生成试次
```

`--evaluate` / `--summarize` 既接受合并后的 `plans/<stage>.json`，也接受编排器写的
`plans/<scene>-<stage>.json`（按文件名合并、按名字去重）。本轮的 `baselines` 计划为 14 条
试次，`--run` 会自动跳过已有 `benchmark.json` 的目录，中断后直接重跑即可；计划落在
`plans/`，逐试次状态在 `runs/plan-status/`。
单条试次的独立复核：`runs/<trial>/metrics.json`、`colmap-phases.json`、
`evaluation/official.json`（非 QUALITY 为 `--pose-only`）。


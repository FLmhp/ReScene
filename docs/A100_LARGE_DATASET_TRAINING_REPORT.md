# A100 大数据集训练报告（ETH3D low-res many-view）

状态：A100 14 条基线已全部终态（`summary-baseline.md`；按最终门禁分类为 4 valid / 1 degraded invalid / 6 algorithm failed / 1 frozen_views_missing / 2 空位，按表），三条候选 6 条评估全部未过门禁，**无候选通过，未进行 holdout 确认**；B 在 A100 上仍为 blocked。
RTX 4090 的矩阵已终结，结果见 §5.1–§5.2 与 §8：golden-kitchen VGGT 12-view 100/7000-step 与
8-view 备用基线已完成；playground 12/8-view 100-step 验收无效；`depth=1.0` 低置信探索 100/7000
完成但不作默认/A100 依据；MV filtered 12-view 100/7000 完成但 `raw_p90_within_4px=false`，
不能写成原始几何通过或胜者结论；4090 与 A100 数值不混合。
A100 数字来自 A100 实跑产物；4090 数字来自 4090 独立 run（golden VGGT/MV 12-view 100/7000、
8-view 备用、playground 无效记录与 `depth=1.0` 低置信探索），两设备结果不混合。历史
5090/503 结果只作趋势参考；模拟 API 输出不作为实测或门禁证据。B 的 A100 路径 blocked；4090
MV filtered 100/7000 已完成但 `raw_p90_within_4px=false`，无原始几何通过/胜者结论；playground raw
forward 不计对照。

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

设备口径：本报告只统计 A100（`locx.top`，A100-PCIE-40GB）上的运行。新租的 RTX 4090 是
**独立设备**，使用独立环境、独立实验队列和独立产物目录；其准备/首次实测状态单独记录在
§5.1–§5.2，已有 golden-kitchen VGGT 12-view 100/7000-step 与 8-view 备用基线 100/7000-step
完成结果（8-view 通过无降级/覆盖检查），playground 12-view/8-view 100-step 均已训练但验收
无效（含降级），后续 7k 停止，playground 12-view `depth=1.5` 诊断已跑但仍无效、7k 严格停止；
`depth=1.1` 几何诊断写出 33,788 个有限点，但验证图 1 在 `>=1.1` 下 0 像素、训练前拒绝，
`depth11/100` 与 7k 均未运行；`depth=1.0` 低置信边界探索（取消 confidence filtering）
100/7000-step 均通过运行完整性门禁（非几何质量证明）；MV-DUSt3R+ 权重已下载，PyTorch3D
0.7.9 与 `torchmetrics[image]==1.6.0` 已安装，全部 `dust3r.inference/losses/model/utils.image`
实际导入通过，`MV_INFERENCE_IMPORT_READY` 后已恢复 `D/mv-env-ready`；但首次 gk12/100 真实
MV 推理在 `inference_mv → model.forward` 报
`No. of reference views should be > 1 if m_ref_flag is True`（非 OOM），队列 exit 5，首次无 MV
结果；`m_ref_flag=True`、`n_ref=4` strict 加载修复已 SHA 部署，`a2` 推理成功产出 NPZ
（506,723 点、total 31.7 s、torch 峰值 3,240 MiB），但 `export_geometry` 因首图重投影
p90=4.789 px 拒绝（原始导出门禁 `p90 > 4 px`；2 px 是此前误用的更严筛点），MV gsplat 未开始；
a2 2px 历史 100-step `validation_registration_rate=0/3` 判 invalid；a3 filtered MV 12/100
已 valid（`raw_p90_within_4px=false`）；MV 12/7000 已完成
（13.99732685/0.26574668/0.59007754），PSNR/LPIPS 优于 VGGT、SSIM 更低，不做胜者结论。不得与本表
A100 数值直接混合或比较，除非以同一代码、同一数据、同一步数和同一 `environment-lock.json`
重新校准。
5090/503 历史结果同理，只能作为趋势参考。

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
五个文件仍逐字节一致。此后 `scripts/a100_large_study.py` 已升级并按 SHA-256 校验后
原子安装到 A100 stage；旧逐字节核对不再代表该文件当前版本。

本轮验证（主线程执行，报告记录）：

- Ruff 对 3 个相关脚本和 `tests/test_offline_experiments.py` 通过。
- 本地 `pytest tests/test_offline_experiments.py`：**21 passed, 2 skipped**（本机无 pycolmap）。
- A100 独立验证目录用真实 pycolmap 跑几何导出用例：**1 passed**。
- A100 stage 的 `scripts/a100_large_study.py` 经 SHA 校验后原子安装，新 SHA-256
  `c9f4a2ffa1aef42fcb3df1892d4d2e965609a1c59b5e0ca003718ec77714b461`；已运行中的进程
  未重启；之后新启动的候选/汇总采用完整 trial 峰值 gate。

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

工具链已逐环验证，A100 14 条基线已全部终态；最终分类与计数见 §8.2，完整逐条状态以
`/home/loch/rescene-data/a100-large-v1/summary-baseline.md` 为准。下表只列已有完整
`metrics.json` 且被单独复核的试次，不把失败/空位补成有效结果：

| 环节 | 证据 |
|---|---|
| 归档下载 | 8 个归档于 2026-11-29 00:10（CST）全部落盘并逐档 SHA-256 通过；四场景 `ready/80/160/250` 与参考模型已就位 |
| staging | `terrains` 15.6 s（解压 4.4 s + 0.8 s、冻结 10.3 s，322 帧 eligible、8 验证视角）；其余三场景同样由 `a100_stage_data.py` 解压并冻结 |
| GPU 冒烟 | `terrains` FAST 80 帧 100 步：`photometric_step=99`、`spz=1.17 MB`、`total_seconds=48.1`、geometry 峰值 19,422 MiB |
| 官方评估 | `terrains` QUALITY 250 与 `delivery_area` QUALITY 160/250 已 `available=true`、`point_metric_method=eth3d_official`；`delivery_area` QUALITY 250 的 `point_fscore=0.0`，不能写成已通过 |
| 队列 | A100 本批已结束，02:47 UTC 实测 GPU 0 MiB/0%，无 supervisor/colmap/gsplat 试次进程；`/home/loch` 余 88 GB；`plan confirm` 输出 `no candidate passed its gates` |

冒烟试次 `valid=false`，原因 `frozen_views_missing`：FAST（无 BA）的 VGGT 稀疏点只覆盖
15/80 帧，8 个冻结验证视角仅 1 个有点（`validation_registration_rate=0.125`）；同一场景
BALANCED（含 BA）为 8/8。`vggt_query_coverage` 被 `ProfileConfig` 归为 BA 专属，
FAST 不能直接启用，因此 **FAST 臂在 80 帧 rig 序列上无法满足冻结验证门禁**，其失败按
`trial_failure=frozen_views_missing` 记录并继续队列，不作为环境问题。

**100-step smoke 与原计划的差异**：原计划指定 `delivery_area` FAST 80 帧 100 步；实际
执行的是 `terrains/80` FAST 100 步（48.1 s，`photometric_step=99`，geometry 峰值
19,422 MiB，`valid=false`，`frozen_views_missing`），**没有在 `delivery_area` 跑
100-step smoke**。随后补跑 `terrains/80` BALANCED 100 步（`smoke-t2`，`valid=true`，
PSNR 13.020、SSIM 0.633、LPIPS 0.787）和 BALANCED+`vggt_query_coverage` 100 步
（`smoke-t4`，`degraded=ba_failed`，`valid=false`）；`smoke-t3-fast-coverage-100`
只有 spec、未执行。因此计划中的 `delivery_area` 100-step smoke **未按原样完成**，不能写成
已完成；`terrains` BALANCED smoke 只证明 100 步训练/导出/验证在 BALANCED 路径可运行，
不等同于原定 `delivery_area` FAST smoke。

#### 全局 30h 截止与守护（已启动，截止分支未触发）

`/home/loch/orchestrate.sh` 对每场景分别设置 `baselines --deadline-hours 12`、
`candidates --deadline-hours 10`、`confirm --deadline-hours 6`，每次都会重置，因此**不能保证**
从首次启动起算的 30h 全局上限。一次性绝对截止守护现已启动并核实：PID **167426**，日志
`D/logs/deadline-guard.log` 首行 `guard_ready`，root PID **22826**、start ticks **869777**、
deadline epoch **1795985838**。若原编排提前结束则守护自行退出；到期只对该 PID 起源子树按
PID+starttime 校验后停止，异常时恢复被暂停的进程。**截止分支尚未实际触发，不能声称已验证
终止效果**；A100 本批已结束，守护随原编排结束退出。

#### 已结束且有完整 `metrics.json` 的试次（节选）

A100 共 14 条基线均已终态（含无 `metrics.json` 的失败/空位），完整分类见 §8.2；本节只列
已有完整指标且经单独复核的试次，不用失败/降级值填充门禁。

`gsplat 峰值` 是 `metrics.json` 的训练器自报 `peak_vram_mb`；`几何峰值` 是 supervisor 在
`resources/*.json` 记录的该 trial 进程树在 geometry 阶段的峰值（含 VGGT）。两者口径不同，
不能互相替代。`F1` 为官方 `max_correspondence_distance=0.02 m` 的结果；`—` 表示该路由只做
`--pose-only` 或官方评估尚未执行。括号值来自失败/降级路径，只作记录，不参与门禁。

| 场景 | 路由 | 帧 | valid | PSNR | SSIM | LPIPS | 注册率 | 验证注册率 | 用时 s | gsplat 峰值 MiB | 几何峰值 MiB | F1（0.02 m） | ATE m | 旋转误差 ° |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| terrains | BALANCED | 80 | true | 23.449 | 0.8573 | 0.2351 | 1.00 | 1.00 | 520.7 | 1,693 | 28,018 | 0.008647 | 0.1009 | 20.14 |
| terrains | FAST | 80 | false | (20.967) | (0.7603) | (0.3798) | 1.00 | 0.125 | 184.6 | 1,080 | 19,422 | — | — | — |
| terrains | QUALITY | 250 | true | 21.148 | 0.8798 | 0.2680 | 1.00 | 1.00 | 3249.4 | 1,504 | 860 | 0.000431 | 0.0922 | 9.23 |
| delivery_area | BALANCED | 80 | true | 22.119 | 0.8312 | 0.2713 | 1.00 | 1.00 | 496.1 | 1,937 | 28,018 | —（pose only） | 0.2915 | 2.08 |
| delivery_area | FAST | 80 | false | (22.061) | (0.8684) | (0.2593) | 1.00 | 1.00 | 280.5 | 1,250 | 36,538 | — | 0.1573 | 2.64 |
| delivery_area | QUALITY | 160 | true | 17.929 | 0.7602 | 0.5293 | 0.99 | 1.00 | 2087.5 | 750 | 862 | 0.0 | 2.0432 | 146.57 |
| delivery_area | QUALITY | 250 | true | 21.937 | 0.8529 | 0.3162 | 1.00 | 1.00 | 3347.5 | 899 | 862 | 0.0 | 1.9332* | — |
| playground | QUALITY | 160 | true | 17.812 | 0.6961 | 0.2776 | 0.90 | 0.88 | 2522.7 | 5,489 | 874 | 0.0000547 | — | — |

（`terrains` BALANCED 与 `delivery_area` BALANCED 的 28,018 MiB 是两次独立
`resources/*.json` 记录，不是表格复制错误；两条都是 80 帧 VGGT/BALANCED 配置。以
`delivery_area` QUALITY 250 为例，`resources` 的整 trial `peak_owned_gpu_mib_sampled=1,656`，
其 `geometry` 为 862、`training` 为 1,656；表中 `几何峰值`/`gsplat 峰值` 分列，不能把 862
当作整 trial 峰值，也不能与训练器自报的 `peak_vram_mb=899` 混为同一口径。）

`playground` QUALITY 160 是第 10 条结束的基线：`trial_validation.valid=true`，但验证覆盖为
**7/8（0.875）**，不是 8/8；注册 144/160（0.90）。总耗时 2522.65 s（wall 2525.14 s），
`mapping=665.8 s`、`patchmatch=1231.9 s`、`training=576.5 s`；`gaussian_count=3,633,479`、
`dense_point_count=329,857`、`ply=857.5 MB`、`spz=63.6 MB`、`reprojection_error=0.926 px`。
训练器峰值 5,488.6 MiB；supervisor 记录的整 trial 进程树峰值为 **8,332 MiB**（其中 geometry
874 MiB、training 8,332 MiB）。官方 F1 已可读：`point_fscore=0.0000547`（`available=true`、
`eth3d_official`），数值极低，不能写成门禁通过；表中保留精确值，不用“待评估”掩盖已评估结果。

`terrains` BALANCED 明细：`photometric_step=19999`、`training_seconds=463`、`gaussian_count=1,083,548`、
`ply=255.7 MB`、`spz=19.2 MB`、`reprojection_error=0.64 px`、`degraded=null`；官方评估
`point_accuracy=0.0049`、`point_completeness=0.0356`（点云来自 gsplat 最终 PLY，未做 dense MVS）。
该 F1 记录另存为 `evaluation/official-f1-gsplat.json`，因为批量 `--evaluate` 对非 QUALITY
路由统一使用 `--pose-only`（QUALITY 才用 dense 点云做官方 F1）。

`terrains` FAST 完成了 7,000 步训练并写出 `metrics.json`（PSNR 20.967、SSIM 0.760、
LPIPS 0.380、184.6 s、gsplat 峰值 1,080 MiB），但**冻结视角校验不通过**：8 个验证视角中 7 个缺少
稀疏支撑（`trial_failure.missing_sparse_support`），因此没有 `trial_validation.json`、
不计入有效试次；它的 photometric 数值同样来自稀疏覆盖不足的模型，不能与 BALANCED 比较。

`delivery_area` FAST 是另一种失败路径：FAST 首轮（`vggt_query_frames=8`、无 BA）的稀疏
重建为空点集，流程按设计回退到带 BA 的配置（`degradation.json` 记 `reason=empty_sparse`，
`config.use_bundle_adjustment=true`），回退后得到 80 相机 / 25,157 点的模型；回退配置随后
完成 7,000 步训练并写出 metrics，但驱动把“出现过降级”的试次记为失败
（`trial_failure={"reason":"degraded"}`），不进入门禁。两种失败模式合起来说明：
**FAST（7k 步、8 个 query 帧、无 BA）在 4 相机 rig 序列上不可用**，既有稀疏支撑不足，
也有空重建，不能只按“验证视角缺失”一种口径解释。

`delivery_area` QUALITY 160 的 PSNR 17.929、LPIPS 0.529 可能受稀疏点少影响，但**不能把低分
全部归因于点云密度**：COLMAP 稀疏模型 11,391 点、dense 69,522 点、458,019 个 gaussian 是事实，
而官方评估同时给出 `pose_ate=2.0432 m`、`pose_rotation_error=146.57°`（独立复核 scale=0.3646，
159/159 相机参与对齐），说明全局位姿对齐本身已经失败。该 run 的 `point_fscore=0.0`
（accuracy/completeness 均 0）在 0.02/0.2/1.0/2.0 m 四档阈值下都为 0，与“点云和参考扫描
未形成可计分重叠”一致；这可能是全局对齐/配准失败，也可能包含覆盖或几何问题。因此 F1=0
不能当作“几何密度差”的度量，也不能证明全部由对齐误差造成；该 run 只保留 photometric
记录，官方 F1 不参与跨场景比较或门禁。逐视角 PSNR 仍为 25.6/19.9/17.0/18.7/19.1/14.9/10.8/17.4 dB。

`delivery_area` QUALITY 250 于 2026-11-29 02:00（CST）/18:00 UTC 落地：PSNR **21.9373**、
SSIM 0.8529、LPIPS 0.3162，注册 250/250、验证 8/8，总耗时 3347.5 s；mapping 707.2 s、
patchmatch 2193.8 s、training 395.5 s，dense 437,813 点、575,872 gaussian，reprojection 0.998 px。
官方 F1 已可读：`available=true`、`point_metric_method=eth3d_official`、`point_fscore=0.0`
（accuracy/completeness 均 0），不能写成已通过。`*` 是独立只读复核：
用同一 frozen→reference 映射重算相似变换，scale 0.3967、ATE 1.9332 m、中位 1.429 m、p90 2.843 m，
仅 0.4% 相机在 2 cm 内；与 160 帧同属全局对齐异常。故 21.937 dB 只证明该重建内部的 photometric
拟合，不能证明其全局几何或官方 F1 可用。

`delivery_area` 两条 80 帧试次的差异（BALANCED 22.119/0.8312，FAST 回退后 22.061/0.8684）说明：
FAST 行的括号数值来自“空稀疏 → 回退 BA”的降级路径（`gaussian_count=768,712`、
`reprojection_error=1.11 px`），不能当作 FAST 路线的成绩与 BALANCED 比较；表中保留数值只为
记录降级路径确实跑通，门禁不采用。

其余已终态基线的原始摘要（`summary-baseline.md`；不把无指标试次补成数值）：

- `playground` QUALITY 250：PSNR 15.890 / SSIM 0.641 / LPIPS 0.475，注册 0.98、验证 0.875，
  total 4241.9 s、mapping 1550.5 s，trial 采样峰值 5,884 MiB，F1 **0.016477**；`valid=yes`
  但验证仅 7/8，不能写成 8/8。
- `forest` BALANCED 80：PSNR 18.768 / SSIM 0.588 / LPIPS 0.362，注册 0.975、验证 1.0，
  total 809.2 s、mapping 214.5 s，trial 采样峰值 34,652 MiB；`valid=no`、
  `failure.reason=degraded`，无 F1。
- `playground` FAST/BALANCED 80、`forest` FAST 80 与 `forest` QUALITY 250 都是训练前
  `command failed (1)`：无 `metrics.json`，mapping 分别 212.3/162.3/195.5/— s，trial 采样峰值
  36,456/36,456/34,652/1,154 MiB；不能从这些空位推断质量。
- `terrains` FAST 80 有 metrics 但 `valid=no`，失败为 `missing_sparse_support`（验证仅
  1/8）；它是 `1 frozen_views_missing` 记录，不是有效 FAST 基线。

`terrains` QUALITY 250 明细：注册 250/250、验证 8/8，`mapping=385 s`、`bundle_adjustment=31 s`、
`patchmatch=2347 s`、`fusion=20 s`、`meshing=7 s`、`training=436 s`（合计 3249 s，54 min）；
`gaussian_count=929,514`、`ply=219.4 MB`、`spz=15.9 MB`、`dense_point_count=1,799,552`、
`reprojection_error=0.69 px`。官方评估：`pose_ate=0.092`、`pose_rotation_error=9.23°`（均优于
80 帧 BALANCED 的 0.101 / 20.14°），但 `point_fscore=0.00043`（accuracy 0.00024、
completeness 0.0021）。逐视角 PSNR 离散度很大（11.5–26.7 dB），与个别视角被遮挡或错配的
解释一致；这也可能压低 photometric 均值，但本报告没有做逐视角遮挡/错配归因，不能把
250 的均值低于 80 帧 BALANCED（23.449）直接当作“密集化降质”的证明。

对 `terrains` QUALITY 250 的既有 `evaluation/aligned-reconstruction.ply` 做只读阈值扫描
（未写 run、未改队列）：0.02/0.05/0.1/0.2 m 的 F1 为
0.000431/0.002650/0.024085/**0.285283**，accuracy 为
0.000240/0.001399/0.013354/0.228166，completeness 为
0.002126/0.024961/0.122654/0.380544。相机中心对齐残差 RMS 0.0922 m、中位 0.065 m、p90 0.1347 m，
只有 6.4% 相机落在 2 cm 内。该扫描支持“2 cm 阈值下的 F1 被低频全局偏移压低”，但 0.2 m 时
F1 仍只有 0.285，说明几何完整性也有限；不能反过来说“几何质量好、只是对齐差”。F1 继续只作
弱信号，必须与 ATE、尺度和阈值扫描一起读。

`playground` FAST（非 BA）在 geometry 阶段得到 `empty_sparse`；BA retry 日志为
`Not enough inliers per frame, skip BA`，随后回退 COLMAP sparse 仅 31/80 帧；wall 314.0 s，
没有 `metrics.json`，`trial_failure=algorithm`。`playground` BALANCED 的 BA 为 8/1024，
retry 16/2048 均失败；COLMAP fallback 仅 40/80 帧，训练启动即被 `registered_split` 拒绝
（`Selected validation sources are missing from registered images`）；wall 279.0 s，没有
`metrics.json`，几何峰值 36,456 MiB。已有 SHA 与实际验证源映射已核对一致；`playground`
QUALITY 160 为 144/160 注册、验证 7/8。以上是已观察原因，**不宣称已排除一切程序缺陷**：
这些失败说明该 80 帧 rig 上 VGGT/COLMAP 没有可用基线，但根因或代码缺陷仍可能未被发现。

A100 队列已结束（2026-11-29 02:47 UTC 只读核对）：GPU 0 MiB / 0%，无
supervisor/`colmap_runner`/`gsplat_runner` 试次进程；`/home/loch` 余 **88 GB**；
`orchestrate.log` 的 `plan confirm` 输出 `no candidate passed its gates`，`LAUNCHER_DONE`。
此前有 8 条 `ionice`/`nice` 低优先级分片连接，从 A100 已存 VGGT 权重传往 4090；A100 GPU
队列未改，但并行网络/磁盘读取可能影响该段 CPU/IO 与试次耗时，不能把所有试次称为无干扰
独占。VGGT 权重随后已完整重组并通过 SHA-256，`MVDp_s2.pth` 也已下载完成
（SHA-256 `418118dc...`）。`summary-baseline.json`（01:43）早于 `delivery_area` 250 落地，
是旧汇总；最终以 `summary-baseline.md`（主线程核对：14 条终态，4 valid / 1 degraded invalid /
6 algorithm failed / 1 frozen_views_missing / 2 空位）及 per-run `metrics.json`/
`resources/*.json` 为准，不引用旧 ETA 或旧汇总。

## 4. A：三条候选与门禁

| candidate | 场景/尺寸 | overrides | 目标 |
|---|---|---|---|
| `fast-depth15` | delivery_area/playground 80 | `vggt_depth_confidence=1.5` | 更稀疏点云下 FAST 是否可接受 |
| `balanced-track64k` | delivery_area/playground 80 | `vggt_track_observation_limit=65536` | 提高跨场景注册 |
| `quality-global` | delivery_area/playground 250 | `colmap_mapper=global` + 复用基线 `database.db` | 减少增量漂移/耗时 |

三条均为原计划正式候选；`fast-depth15` 与 `balanced-track64k` 仍按原计划留待正式候选，
不因 4090 早期准备、本段 80 帧排查或基线不可判定而取消、替换或提前判死。

门禁：PSNR 下降 ≤0.15 dB（`balanced-track64k` ≤0.20），SSIM 下降 ≤0.01，LPIPS 上升
≤0.01，注册率下降 ≤0.01，显存峰值 ≤37 GiB；速度门禁按候选分别取 0.85/0.85 或 BA 峰值
0.90/0.90 且 `mapping_seconds` 0.80。显存门禁读取 supervisor 记录的**整试次进程树峰值**
（`resources.peak_owned_gpu_mib_sampled`，缺失时取 `phase_gpu.*.peak_owned_mib` 最大值），
并与训练器 `peak_vram_mb` 取大；缺少 supervisor 峰值时记 `gpu_headroom_missing` 并失败，
不会仅凭训练器峰值通过。官方 F1 仅在两个开发场景、且参考资产可用时作为门禁；
参考缺失时记 `point_fscore unavailable` 而不伪造。

`fast-depth15` 的门禁在 rig 数据上**结构性不可判定**：`gate()` 先看基线是否
`valid`，而 FAST 80 基线实测已分别得到 `degraded`（`delivery_area`）、
`frozen_views_missing`（`terrains`）和 `algorithm`/`empty_sparse+ba_failed+colmap_sparse`
（`playground`），三个场景都没有有效 FAST 基线，因此该候选只能得到 `baseline_unusable`。
这不按“候选失败”记账，而是按数据集的结论记账：**FAST 路线在 4 相机 rig 序列上没有可用基线**。
候选试次仍会执行并留下 metrics，便于将来在非 rig 数据上复核；该候选也仍保留为正式候选，
`baseline_unusable` 是基线状态，不是取消该候选。4090 上用 `vggt_depth_confidence=1.5`
跑 playground 12-view 100-step 只是独立诊断（§5.2.4），已跑仍 `empty_sparse`/BA fallback、
验证 1/2，无效；`depth=1.1` 诊断虽写出 33,788 个有限点，但验证图 1 为 0、训练前阻断
（§5.2.5）。`depth=1.0` 低置信边界探索接受置信度 floor、等价取消 confidence filtering，
100/7000-step 均通过运行完整性门禁（非几何质量证明）；也不是默认基线或 A100 80-view
晋级。以上都不是 A100 正式候选记录，也不能充作其门禁。

`balanced-track64k` 的基线也不完整：`delivery_area` BALANCED 80 有效（ATE 0.2915 m），
`playground` BALANCED 80 只注册 40/80 且训练前被 `registered_split` 拒绝。门禁要求两个开发
场景都通过，因此按当前门禁该候选在 `playground` 上结构性不可通过；它仍保留为正式候选，
`delivery_area` 的正式记录仍会保留，不把基线问题改写成候选失败。`quality-global` 的两个
QUALITY 250 基线均已终态；`delivery_area` 已出现 ATE 1.9332 m 的全局对齐异常、官方 F1=0.0；
`playground` 250 已结束。两条正式评估均为 `candidate_unusable`、无候选通过（§4.1）。
4090 的同设备提前对照见 §5.1，不改变 A 的门禁判定。

三条候选的 overrides 已用 `ProfileConfig.with_overrides` 逐条校验（值原样保留：
`vggt_depth_confidence=1.5`、`vggt_track_observation_limit=65536`、
`colmap_mapper=global` + `colmap_mvs_iterations=3`），配置层不会在开跑前拒绝。

`quality-global` 的“复用基线匹配库”前置条件已在真实基线上验证：`prepare_matching_db
("terrains", 250)` 把 142,815,232 B 的 `database.db` 复制到
`<archive>/matching/terrains-250.db` 并校验 SHA-256，第二次调用命中缓存直接返回；
基线缺库或 `trial_validation` 无效时按场景跳过而不是整批失败。

### 4.1 候选最终门禁（`summary-candidate.md`）

`summary-candidate.md` 的 3 个候选共 6 条评估**全部未过门禁**：

| candidate | 场景 | passed | failures | PSNR delta | seconds ratio |
|---|---|---|---:|---|---:|---:|
| `fast-depth15` | delivery_area | no | `candidate_unusable` | — | — |
| `fast-depth15` | playground | no | `candidate_unusable` | — | — |
| `balanced-track64k` | delivery_area | no | `psnr`, `total_seconds` | **-0.434** | **0.995** |
| `balanced-track64k` | playground | no | `candidate_unusable` | — | — |
| `quality-global` | delivery_area | no | `candidate_unusable` | — | — |
| `quality-global` | playground | no | `candidate_unusable` | — | — |

`balanced-track64k` 仅在 `delivery_area` 进入差值门禁，但 PSNR `-0.434 dB` 与耗时比 `0.995`
均不通过；其余 5 条为 `candidate_unusable`。因此 **无候选通过，未进行 seed 43/44 与 holdout
确认**；门限未改写。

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

**A100 结论：blocked（本轮未执行）**，阻塞证据：

> 设备边界：新租的 RTX 4090 由主线程另行验证 MV-DUSt3R+，使用独立环境与独立权重缓存；
> 未来的 4090 8/12 视图结果不属于本 A100 报告，也不能在未做同代码/同数据/同步数校准的情况下
> 与本报告的 A100 VGGT 数值直接比较。A100 的 B 仍按下列阻塞记录，不因 4090 有准备进展而改写为
> “A100 已执行”；4090 首次推理因 `m_ref_flag` 断言失败（非 OOM），修复后 `a2` 推理成功产出
> NPZ（12 图、506,723 点），但 `export_geometry` 因首图重投影 p90=4.789 px 拒绝，MV gsplat
> 未开始、无对照结果（见 §5.1.1）。

1. 权重：`MVDp_s2.pth`（7,938,711,245 B）经 `hf-mirror.com` 分块拉取时，8 路探针可到
   439 KB/s，但实际分块作业持续速率跌至约 1 KB/s，并反复出现 `curl: (56) Recv failure`
   连接重置；7.9 GB 在本轮时间窗内不可完成。manifest 与 SHA-256 已固定
   （`configs/datasets/mvdust3r-weights.json`），下载器支持断点续跑。
2. 环境：`pytorch3d 0.7.8` 的扩展编译失败，`p3d-build.log` 原文为
   “detected CUDA version (13.4) mismatches the version used to compile PyTorch (12.4)”。
   训练用 `.venv` 实测 `torch 2.12.0+cu130`，说明编译期 import 到的是另一个 cu124 的
   torch（解释器/路径遮蔽），本轮未定位到具体来源；`FORCE_CUDA=0` 重试仍在同一检查处退出。
   上述是 **A100** 的 B 阻塞证据；4090 的 PyTorch3D 失败根因不同（0.7.8 tag 缺失导致
   checkout 失败、正从 v0.7.9 源码重建），见 §5.1，不能把两者混为同一环境结论。
3. 桥接与对照脚本已就绪：`scripts/mvdust3r_infer.py`（含 224 中心裁剪的像素/内参回映）
   与 `scripts/mvdust3r_experiment.py`。4090 上 `a2` 的 `m_ref_flag=True`、`n_ref=4` strict
   加载修复 SHA `1dc10e01...` 已部署；最新单视图 tracks + 4px 规则部署 infer SHA
   `16a62d7900ba66dbb480c32be5488486db48b405d8b0d3ffa6e5ba9fbccf822f`、exporter SHA
   `db998d23aacb68e1e7ec8a4e70821a96d682f7a9855fdcc99653dd81811ddd03`、queue SHA
   `2cb1050358be9e77f341ebeb35d48ac949b5aa197a91bcc203a1af7ebfcb350f`；本地 Ruff 通过，
   pytest 48 passed、3 skipped。`a2` 推理成功产出 NPZ，但 `export_geometry` 因首图
   p90=4.789 px 拒绝，MV gsplat 未开始。a2 2px 历史 100-step 因 validation 0/3 判 invalid，
   导出二进制 12 图 num_points2D=num_points3D=0；a3 filtered 4px 12/100 已 valid：12/12
   注册、验证 3/3、PSNR 14.80799421、retained 423,582/83.5924%、`raw_p90_within_4px=false`；
   gk-full/7000 已完成：MV 13.99732685/0.26574668/0.59007754；PSNR/LPIPS 优于 VGGT、SSIM
   更低，不做胜者结论。tracks 真机 pycolmap 4.2 定向 + binary 重载 5 passed /
   0.31 s（首次 fixture `z=2.5` 漏除深度，修正后通过；临时目录已删，仅日志
   `D/logs/validation-geometry-tracks.log`）；需逐帧报告保留率/覆盖/原始误差，不能把 2px
   历史、filtered MV 或原始几何写成通过。

### 5.1 RTX 4090 独立设备准备与运行状态

以下为主线程核对的**实际准备/运行状态**，不是 MV 结果；与 A100 表格分开记录。4090 首次
GPU smoke 已通过，golden-kitchen VGGT 12-view 100/7000-step 与 8-view 备用基线 100/7000-step
均已完成（8-view 通过无降级/覆盖检查），结果见 §5.2/§5.2.3；playground 12-view/8-view
100-step 已训练但验收无效（含降级），后续 7k 停止；playground 12-view `depth=1.5` 诊断已跑，
但仍 `empty_sparse`/BA fallback、验证 1/2，7k 严格停止；`depth=1.1` 几何诊断写出
33,788 个有限 sparse 点，但第一张验证图 `01477833684731883598_cam04.png` 在 `>=1.1` 下
0 像素、第二张 3,719，训练前明确拒绝，`depth11/100` 与 7k 均未运行；`depth=1.0` 低置信
边界探索（取消 confidence filtering）100/7000-step 均通过运行完整性门禁（非几何质量证明），
结果见 §5.2.6。MV 权重已下载，PyTorch3D 0.7.9 与 `torchmetrics[image]==1.6.0` 已安装；
全部 `dust3r.inference/losses/model/utils.image` 实际导入通过，`MV_INFERENCE_IMPORT_READY` 后
已恢复 `D/mv-env-ready`（日志 `D/logs/mv-import-setup.log`）。首次 gk12/100 真实 MV 推理在
`inference_mv → model.forward` 报
`No. of reference views should be > 1 if m_ref_flag is True`（非 OOM），队列 exit 5；
MV-DUSt3R+ 当时尚无可用 sparse/对照结果；后续 a3 filtered 12/100 与 7000-step 已完成。`m_ref_flag=True`、`n_ref=4` strict 加载修复已本地验证
并 SHA 部署；`a2` 推理成功产出 NPZ（12 图、506,723 点、total 31.7 s、torch 峰值 3,240 MiB），
但 `export_geometry` 因首图重投影 p90=4.789 px 拒绝（原始导出门禁 `p90 > 4 px`；2 px 是此前
误用的更严筛点）；a2 2px 历史 100-step `validation_registration_rate=0/3` 判 invalid；a3
filtered 4px 12/100 已 valid（`raw_p90_within_4px=false`）；MV 12/7000 已完成
（13.99732685/0.26574668/0.59007754），PSNR/LPIPS 优于 VGGT、SSIM 更低，不作胜者结论
（§5.1.2–§5.1.3）。MV gsplat 对照尚未完成（§5.1.1）。

首次 GPU smoke 记录：gsplat rasterization 已运行，但 pycolmap 初始缺 `libSM.so.6`；按既有
`bootstrap_5090.sh` 将 SHA 验证的 `libsm6`/`libice6` 解包至 `D/system-libs`（未改全局环境），
用该目录与 venv 的 `cuda_runtime` 设置 `LD_LIBRARY_PATH` 后重跑 `scripts/smoke_gpu.py` 成功；
输出 torch 2.12.0+cu130、CUDA 13.0、RTX4090、numpy 1.26.4。

| 项 | 实际状态 |
|---|---|
| GPU / 显存 | RTX 4090 / 24,564 MiB |
| 驱动 / 系统 CUDA | 580.105.08 / CUDA 13.0 |
| 数据盘 / 工作目录 | `/root/autodl-tmp` 100G；`/root/autodl-tmp/rescene-mv4090` |
| golden-kitchen | 25 张，`SHA256SUMS` 全部校验通过；`SHA256SUMS` 文件本身 SHA-256 `dfd5929c1e6cfbed3f271e9af1a1ce658423c5dd717389f7881f6f800317f4a8` |
| playground/80 | 图像与 `frozen.json` 已从 A100 安全传输；按 `frozen.json` 的 80 个 `source_sha256` 全部校验 |
| `playground-80.tar` | SHA-256 `d82ee021938f475d59c26fc0c811d7517d166a9be15ef789166d6eabc1487f81` |
| `vendor.tar` | SHA-256 `d3439479a58590ac9050360e17464f01c44c94aa5959954b312de919e3b73329` |
| `MVDp_s2.pth` | 下载完成；SHA-256 `418118dc4c01d18c7420dff6e911b4a4b874dbd244b99f1f5cbd0005f96de97b`（与计划固定值一致） |
| MV 环境 | Python 3.11 / CUDA 12.4；PyTorch3D 0.7.9 基础构建与 `_C`/curope 导入成功；`torchmetrics[image]==1.6.0` 已安装，全部 `dust3r.inference/losses/model/utils.image` 实际导入通过，`MV_INFERENCE_IMPORT_READY` 后已恢复 `D/mv-env-ready`。`a1` 首次推理失败（非 OOM）；`a2` 推理成功产出 NPZ，但 export 因首图 p90=4.789 px 拒绝，无 MV gsplat（§5.1.1） |
| MV 依赖 | 上游锁定的 `torchmetrics[image]==1.6.0` 已安装；preflight 的 `ModuleNotFoundError` 与修复日志保留，最终入口导入通过记录在 `D/logs/mv-import-setup.log` |
| PyTorch3D 源码 | v0.7.9 固定提交 `33824be3cbc87a7dd1db0f6a9a9de9ac81b2d0ba`；源码归档 SHA-256 `3c7076b9007e1994234e3461081c5394dbfe75966192fe258e336322869fe77d`。0.7.8 tag 缺失导致此前 checkout 失败、v0.7.9 git clone TLS 中断后改用 codeload；日志 `D/logs/mv-env-minimal.log`、`D/logs/mv-env-resume.log`、`D/logs/mv-env-source.log` |
| ReScene 环境 | PyTorch 2.12.0+cu130、CC 8.9；`scripts/smoke_gpu.py` 已通过（torch 2.12.0+cu130、CUDA 13.0、RTX4090、numpy 1.26.4） |
| 4090 environment-lock | SHA-256 `5e5873493c436581864f14f33bd23d885709c2885fac14f81afa68e5caea00df`；`source_tree_sha256` `d74e7ddfb7fee361b158e30cc7bedbabc13473db1a80a55b2404476903a334a3` |
| VGGT 权重 | 先以 8 条 `ionice`/`nice` 低优先级分片从 A100 传输：7/8 完成、第 8 条偏慢后转 4 条续传；完整重组后 SHA-256 `f164acf60724910d8fe1578bb499d800850c7bb0948db7555c413f9fbe60467e` **已通过** |
| VGGT 12/8-view | golden 12-view 100/7000-step 与 8-view 备用基线 100/7000-step 已完成（8-view 有效，§5.2/§5.2.3）；playground 12-view/8-view 100-step 训练但无效（含降级；§5.2.1/§5.2.2），后续 7k 均停止 |
| 4090 后续诊断 | `depth=1.5` 12-view 已跑仍无效（验证 sparse 1/2、7k 停止）；同 12 图 FP32 控制 `>=1.5` 仍为 0，不支持单纯 BF16 舍入导致空稀疏（§5.2.4）。`depth=1.1` 写出 33,788 个有限点，但验证图 1 在 `>=1.1` 下 0 像素、训练前拒绝，`depth11/100` 与 7k 未运行；`depth=1.0` 低置信边界 100/7000-step 均通过运行完整性（非几何质量证明）。**1.0 取消 confidence filtering，绝非默认 baseline/A100 gate/晋级**（§5.2.4–§5.2.6） |
| 4090 MV 推理 / 导出 | a1 `m_ref_flag` 断言失败（非 OOM，attempt 保留 `D/queue/attempts/golden-kitchen-mv-12-100-a1`）。a2 NPZ 12 图/506,723 点，exporter 首图 p90=4.789 px 超过原始 4 px 门禁被拒。a2 2px 历史 invalid：PSNR 14.74612745/SSIM 0.36033767/LPIPS 0.77299988、validation 0/3、gaussians 221,003、total 48.8 s；导出二进制 num_points2D=num_points3D=0。a3 filtered 4px 12/100 **valid**：12/12 注册、验证 3/3（`00.png`/`08.png`/`24.png`）、无降级、step99；PSNR 14.80799421/SSIM 0.35611949/LPIPS 0.72488566、total 79.269 s、training 17.44 s、trainer峰值 544.06 MiB、gaussians 423,582；raw 506,723→retained 423,582（去 83,141，83.5924%），`raw_p90_within_4px=false`；7k 已完成：MV 13.99732685/0.26574668/0.59007754，PSNR/LPIPS 优于 VGGT、SSIM 更低，不作胜者结论。raw forward：playground depth10 602,112 / default8 401,408 / golden 4 200,704 全有限，均无 PnP/训练/对照；tracks 真机 5 passed/0.31 s。无 MV 对照完成/胜者结论（§5.1.1–§5.1.3） |

**调度原则（已执行）**：4090 的环境与权重就绪后，**独立提前**跑同设备的
VGGT vs MV-DUSt3R+ 对照（8/12 视图，固定同代码/同数据/同步数），不等待 A100 的 14 条基线
或某个候选筛选完成；A100 队列随后已全部结束（§8.2）。4090 的提前结果只作为同设备对照和
预筛，**最终合并、候选晋级与默认值结论仍以 A 的既定门禁为准**。当前 golden-kitchen VGGT
12-view 100/7000-step 与 8-view 备用基线 100/7000-step 均已完成（8-view 有效，见 §5.2/§5.2.3）；
playground 12-view 与 8-view 100-step 均已训练但验收无效（含降级；见 §5.2.1/§5.2.2），后续
7k 均停止。playground 12-view `vggt_depth_confidence=1.5` 诊断已跑但仍 `empty_sparse`/
BA fallback、验证 1/2，仍无效，7k 严格停止；`depth=1.0` 低置信边界 100/7000-step 均通过
运行完整性门禁（非几何质量证明）。MV 权重已下载，PyTorch3D 0.7.9 与
`torchmetrics[image]==1.6.0` 已安装，全部 MV 实际入口 imports 通过并恢复
`D/mv-env-ready`；首次真实 gk12/100 MV 推理的非 OOM 断言失败保留在 a1，随后 a3 filtered
12/100 **valid**、MV 12/7000 完成（PSNR/LPIPS 优于 VGGT、SSIM 更低，不作胜者结论），
`raw_p90_within_4px=false`；详见 §5.1.1–§5.1.3。不得把 playground 的无效 100-step
写成有效基线，也不得把已停止的 7k、低置信边界探索或 filtered MV 写成原始几何/对照通过。

`playground` 默认 12-view/8-view 均为 **non-BA VGGT**，`conf_thres_value=5.0`；两跑首轮都
`empty_sparse` 并回退 BA（`degradation.json` 存在）。后续复用原批准 `fast-depth15` 候选的
`vggt_depth_confidence=1.5` 在 4090 跑独立 12-view 100-step 诊断；`geometry.log` 证实非 BA
真实传入 1.5 仍 `empty_sparse`，BA fallback、验证 sparse 1/2=0.5，仍无效，7k 严格停止。
同 seed/模型的前向统计见 §5.2.4：N=3,219,888，`>=5.0`/`>=1.5` 均 0，BF16 `>=1.1` 为 33,788；
同 12 图 FP32 控制 `>=1.5` 仍为 0、`>=1.1` 为 39,267，不支持单纯 BF16 舍入解释。
修正导入顺序后的 `depth=1.1` 几何诊断写出 33,788 个有限点，但验证图 1 在 `>=1.1` 下
0 像素、第二张 3,719，训练前拒绝，`depth11/100` 与 7k 均未运行（§5.2.5）。计划追加
`depth=1.0` 低置信边界探索：**接受置信度 floor，等价于取消 confidence filtering**；不是默认
基线，也不是 A100 80-view 晋级。统计已完成（§5.2.6），`depth10/12/100` 与 7000-step 均
通过运行完整性门禁（非几何质量证明）；不能据此宣称几何可信、原基线通过或可作 A100 gate。
该诊断证据不替代 A100 候选结论，也不能充作 A100 80-view gate。

4090 可恢复对照队列首次以 **PID 12126** 启动，已获取 `D/.gpu.lock`，并已采纳 golden-kitchen
12-view/8-view 与 `depth10` 的 100/7000-step；默认 playground 12/8-view 与 `depth=1.5`
标为 invalid。随后首次真实 `gk12/100` MV 推理失败：模型已正确加载，
`inference_mv → model.forward` 报 `AssertionError: No. of reference views should be > 1 if
m_ref_flag is True`；不是 OOM；队列按规则 exit 5；attempt 保留在
`D/queue/attempts/golden-kitchen-mv-12-100-a1`。根因修复已本地验证并 SHA 部署：MVDp 按官方
demo 构造 `m_ref_flag=True`、`n_ref=4` 的多参考模型并 strict 加载原 checkpoint（4 是内部
参考路径，不复制/更改冻结输入及划分）；`scripts/mvdust3r_infer.py` SHA-256
`1dc10e01d9479863b1ed4ce5d33d494748d41208da3efecfa2eb802594971773`，Ruff 全通过，
offline+queue pytest 39 passed、2 skipped（adapter 部署后 45，见 §5.1.2）。首次 `a1` 完整保留，队列已以新日志
`logs/queue-service-resume-a2.log` 重启；`a2` 真实推理成功并产出 NPZ（固定 12 图、内部 4
参考、506,723 点；模型加载 19.358 s、前向 1.657 s、后处理 2.46 s、total 31.7 s、torch 峰值
3,240 MiB）。但下游 `export_geometry` 以首图重投影 `p90=4.789 px` 拒绝（原始 4 px 门禁），
**MV gsplat 未开始**；每视图 median/p95 见
`D/queue/jobs/golden-kitchen-mv-12-100/sparse-input-v12.json`，最差 p95=10.323 px。保留失败
`a2` 并继续查几何一致性根因，**不放宽原始 4 px 门禁、不伪造坐标、不把 inference 成功写成对照
完成**。同 12 图 FP32 confidence 控制诊断已完成，`>=1.5/5.0` 仍为 0、`>=1.1` 为 39,267，
与 BF16 对照见 §5.2.4/§5.1.1；不修改过去结果，也不改变 A100 队列。另 `playground` 同
depth10/12 冻结输入的 MV 纯模型前向已完成（日志 `D/logs/playground-mv-raw.log`）：
12×224×224、602,112 坐标/置信度全有限，模型加载 17.356 s、前向 1.636 s、torch 峰值
3,240.9 MiB，artifact
`D/diagnostics/playground-mv-depth10-12-raw/{model-output.npz,metadata.json}`；**仅原始网络
前向，未估相机、未导出可训练几何、未训练或对照，不能写成 MV 比较完成**。另 `playground`
默认 8-view 冻结输入 raw forward 已完成：8×224×224、401,408 点/置信度全有限，加载 17.168 s、
前向 0.979 s、torch 峰值 3,203.2 MiB，artifact
`D/diagnostics/playground-mv-default-8-raw/{metadata.json,model-output.npz}`；对应 VGGT 来源
run 因降级无效，**不能作为匹配基线**，该 raw forward 仅前向、无 PnP/训练/对照。`golden-kitchen`
12 视图冻结列表前 4 图 raw forward 也完成：4×224×224、200,704 点/置信度全有限，加载 16.924 s、
前向 0.573 s、torch 峰值 3,167.6 MiB，artifact
`D/diagnostics/golden-kitchen-mv-4-raw/{metadata.json,model-output.npz}`；无 PnP、无训练、不是
配对比较。单视图真实 tracks + 4px 规则已部署（infer `16a62d79...`、exporter `db998d23...`、
queue `2cb10503...`）；4090 真机 pycolmap4.2 定向 + binary 重载 5 passed / 0.31 s（首次 fixture
`z=2.5` 漏除深度，修正后通过；临时测试目录已删，仅日志
`D/logs/validation-geometry-tracks.log`）。a3 filtered MV 12/100 已通过队列验收并自动进入
gk-full/7000（run `D/runs/golden-kitchen-mv-12-100-a3`，12/12 注册、验证 3/3、PSNR
14.80799421、retained 423,582/83.5924%、`raw_p90_within_4px=false`）；MV 12/7000 已完成
（13.99732685/0.26574668/0.59007754，PSNR/LPIPS 优于 VGGT、SSIM 更低，不作胜者结论）。
a2 2px 历史 100-step 仍为 invalid，不能写成通过；当前无 MV 胜者/对照完成结论，不得抢先宣称
比较完成（§5.1.2–§5.1.3）。
队列/driver 本地 Ruff 通过；其 pytest 37 passed、2 skipped（tracks 测试加入后的最新
offline+queue 合计 48 passed、3 skipped，见 §5.1.2）；脚本 SHA
queue=`a85306c8b8d375feaaa848c5e7a7c190da7ed9ffe95f1b6dec8e7154e7c8a56b`、infer=
`fc10673992011597155709441f555e2acfb23edf9635dfc42a015953d0488f54`；driver 旧记录
`afde0a9e62b450073c0f1397a3f534df41cbc05a1e94706f268b6d1b1059ac59` 保留，未由本轮提供新值。

注意：
- 上表的 `playground-80.tar`、`vendor.tar` 和 golden-kitchen `SHA256SUMS` 哈希是**已核验的
  素材/源码归档**，不等同于暂存源快照的最终代码哈希；最终代码哈希仍以实际提交为准。
- VGGT 权重完整重组后 SHA-256 `f164acf60724910d8fe1578bb499d800850c7bb0948db7555c413f9fbe60467e`
  已通过；`MVDp_s2.pth` 下载已完成；MV 环境入口导入已就绪（见 §5.1）。首次真实 gk12/100
  推理失败（`m_ref_flag` 断言，非 OOM），根因修复后 `a2` 推理成功产出 NPZ，但
  `export_geometry` 因首图 p90=4.789 px 拒绝，MV gsplat 未开始、无对照结果。
- 4090 与 A100 的显存、驱动、CUDA 和 compute capability 不同；即使后续得到 MV 的 8/12
  视图结果，也不得未经同代码/同数据/同步数校准就与本表 A100 数值比较。
- 4090 golden-kitchen VGGT 12-view 100/7000-step 与 8-view 备用基线 100/7000-step 已完成
  （8-view 通过无降级/覆盖检查，§5.2/§5.2.3）；playground 12-view/8-view 100-step 均已训练
  但无效（含降级），后续 7k 均停止；`depth=1.5` 12-view 诊断已跑、仍无效，7k 严格停止
  （§5.2.4）；`depth=1.1` 诊断写出 33,788 个有限点，但验证图 1 为 0、训练前阻断
  （§5.2.5）。`depth=1.0` 下界探索接受置信度 floor、等价取消 confidence filtering，不是默认
  基线或 A100 80-view 晋级；统计已完成（§5.2.6），`depth10/12/100/7000` 均通过运行完整性
  门禁（非几何质量证明）。
- `MVDp_s2.pth` 已下载且 SHA-256 与计划固定值一致。此前 PyTorch3D 0.7.8 tag 缺失导致
  checkout 失败、v0.7.9 git clone 又因 TLS 中断，改用固定提交
  `33824be3cbc87a7dd1db0f6a9a9de9ac81b2d0ba` 的 codeload 源码归档构建；源码归档 SHA-256
  `3c7076b9007e1994234e3461081c5394dbfe75966192fe258e336322869fe77d`。之后按上游安装
  `torchmetrics[image]==1.6.0`，全部 `dust3r.inference/losses/model/utils.image` 实际导入通过，
  `MV_INFERENCE_IMPORT_READY` 后恢复了 `D/mv-env-ready`；日志 `D/logs/mv-import-setup.log`。
  首次真实 gk12/100 MV 推理失败：模型已正确加载，`inference_mv → model.forward` 报
  `No. of reference views should be > 1 if m_ref_flag is True`（非 OOM），队列 exit 5，
  attempt 保留在 `D/queue/attempts/golden-kitchen-mv-12-100-a1`；根因修复后 `a2` 推理成功
  产出 NPZ，但 export 因首图 p90=4.789 px 拒绝，无 MV gsplat/对照结果。日志
  `D/logs/mv-env-minimal.log`、`D/logs/mv-env-resume.log`、`D/logs/mv-env-source.log`。

#### 5.1.1 MV gk12/100 推理尝试（a1 失败；a2 推理成功但 export 拒绝）

- 首次队列实例 PID 12126 获取 `D/.gpu.lock` 后启动首次真实 `gk12/100` 推理；模型已正确加载。
- `inference_mv → model.forward` 报
  `AssertionError: No. of reference views should be > 1 if m_ref_flag is True`；**不是 OOM**。
- 队列按规则 exit 5；attempt 完整保留在
  `D/queue/attempts/golden-kitchen-mv-12-100-a1`。
- 根因修复已本地验证并 SHA 部署：MVDp 按官方 demo 显式构造 `m_ref_flag=True`、`n_ref=4`
  的多参考模型，并 strict 加载原 checkpoint；4 是内部参考路径，**不复制/更改冻结输入及划分**。
  `scripts/mvdust3r_infer.py` SHA-256
  `1dc10e01d9479863b1ed4ce5d33d494748d41208da3efecfa2eb802594971773`；Ruff 全通过，
  offline+queue pytest 39 passed、2 skipped（adapter 部署后 45，见 §5.1.2）。首次 `a1` 失败完整保留；队列已以新日志
  `logs/queue-service-resume-a2.log` 重启。
- 修复后 `a2` 真实推理已成功并产出 NPZ：固定 12 图、内部 4 参考、**506,723 点**；模型加载
  19.358 s、前向 1.657 s、后处理 2.46 s、total 31.7 s、torch 峰值 3,240 MiB。
- 但下游 `export_geometry` 以首图重投影 **p90=4.789 px** 拒绝（原始 4 px 门禁），**MV gsplat 未开始**；
  每视图 median/p95 记录在 `D/queue/jobs/golden-kitchen-mv-12-100/sparse-input-v12.json`，最差
  p95=10.323 px。保留下游失败的 a2 作业，继续查几何一致性根因；**不放宽原始 4 px 门禁、不伪造
  坐标，也不把 inference 成功写成对照完成**。
- 修复 MV 几何导出期间，为利用 4090 且不生成伪位姿，`playground` 同 depth10/12 冻结输入的
  MV 纯模型前向已完成：n_ref=4、seed=42，实际 12×224×224 点图，共 **602,112 坐标**和
  **602,112 置信度全有限**；模型加载 17.356 s、前向 1.636 s、torch 峰值 3,240.9 MiB；权重
  SHA `418118dc...96de97b`。artifact：
  `D/diagnostics/playground-mv-depth10-12-raw/{model-output.npz,metadata.json}`。**仅原始网络
  前向，未估相机、未导出可训练几何、未训练或对照**，不能误作 MV 比较完成。
- 同 `playground` 默认 8 视图冻结输入的 MV raw forward 也已完成（但对应 VGGT 来源 run 因降级
  无效，**不能作为匹配基线**）：seed=42、n_ref=4，8×224×224 点/置信度各 **401,408 全部
  有限**；模型加载 17.168 s、前向 0.979 s、torch 峰值 3,203.2 MiB。artifact：
  `D/diagnostics/playground-mv-default-8-raw/{metadata.json,model-output.npz}`。**仅前向，无
  PnP、无训练，不作为完成对照**。
- `golden-kitchen` 12 视图冻结列表前 4 图的 MV raw forward 也已完成：seed=42、n_ref=4，
  4×224×224 点/置信度各 **200,704 全部有限**；模型加载 16.924 s、前向 0.573 s、torch 峰值
  3,167.6 MiB。artifact：
  `D/diagnostics/golden-kitchen-mv-4-raw/{metadata.json,model-output.npz}`。**无 PnP、无训练，
  不是配对比较**。
- 同 12 图 FP32 单次控制诊断已完成：`>=1.5` 与 `>=5.0` 仍为 0，`>=1.1` 为 39,267；
  BF16 对应 `>=1.1` 为 33,788、`>=1.5/5.0` 为 0。更高精度未解决本例 1.5 空点，不支持单纯
  BF16 舍入解释，也不推断全部原因；路径 `D/diagnostics/playground-fp32stats`，日志
  `D/logs/fp32-stats.log`。上游 demo 启动时先打印设备默认 bfloat16，但诊断 wrapper 在调用
  `run_VGGT` 时显式传 `torch.float32`，已独立核验该 autocast 配置下 matmul 输出为
  `torch.float32`；不修改过去结果。
- 因此 **a2 阶段 MV inference 有 NPZ，但没有通过 export 的可用 sparse、没有 MV gsplat，
  也没有 VGGT vs MV 对照结果**；后续 a3 filtered 4px 才进入有效 run（§5.1.3）。

#### 5.1.2 MV 导出：门禁更正、2px 历史 run(a2) 与 4px 修复（完成）

- **门禁更正**：本地 `scripts/export_experimental_geometry.py:87` 的原始导出门禁是
  `p90 > 4 px` 拒绝，不是此前报告反复写的 2 px。2 px 是此前错误采用的更严格独立筛点算法，
  不能与原始导出门禁混称。
- `a2` 首图 p90=`4.789 px`，已超过原始 4 px 门禁，因此被 exporter 拒绝；首帧优化内参/位姿后
  p90 仍约 **3.1 px**，其他帧约 **3.6–7.2 px**，仍不能据此宣称原始几何通过。
- **历史 2px 试次（run `...-a2`，保留、区分）**：早先 2px 历史 run
  `D/runs/golden-kitchen-mv-12-100-a2` 已真实跑完 100 步：PSNR **14.74612745**、SSIM
  **0.36033767**、LPIPS **0.77299988**，`photometric_step=99`、12/12 有 pose、
  `gaussian_count=221,003`、总耗时 48.8 s；但 `validation_registration_rate=0/3`，队列判
  **invalid**，不能称通过。该跑使用错误采用的 2 px 筛点，属于历史试次，不能改写为原始通过。
  队列已以 `logs/queue-service-resume-a3.log` 重启，并用新 seed 缓存名保留旧 `a2` 原始 NPZ；
  不能覆盖或改写旧 a2 结果。
- **根因**：导出的二进制 12 张图均为 `num_points2D=num_points3D=0`，尽管 NPZ 每视图已有真实
  预测对应。需要把每个 3D 点只写成它自己源图的**单视图观测**，不造多视图 tracks。
- **4px 前瞻估计（非实测）**：基于旧 a2 原始 506,723 点的只读统计，按真实 exporter 门禁
  一致的 4px 逐帧保留率约 **64.62%–91.72%**（旧 2px 为 20.75%–62.36%）。这只是筛选前估计，
  新版本实际 PnP/筛点结果必须以新 meta 为准，不能写成已完成或已通过。
- **单视图真实 track 导出与 4px 规则已部署**：infer SHA
  `16a62d7900ba66dbb480c32be5488486db48b405d8b0d3ffa6e5ba9fbccf822f`，exporter SHA
  `db998d23aacb68e1e7ec8a4e70821a96d682f7a9855fdcc99653dd81811ddd03`，queue SHA
  `2cb1050358be9e77f341ebeb35d48ac949b5aa197a91bcc203a1af7ebfcb350f`。PnP 失败或
  inlier<4 仍直接报错，不用 `I`/`ones` 假回退；本地 Ruff 通过，pytest **48 passed、3 skipped**。
- 4090 真机 pycolmap 4.2 定向测试 + 既有 binary 重载：**5 passed / 0.31 s**。首次测试因
  fixture 对 `z=2.5` 投影漏除深度失败，修正后通过；临时测试目录已删除，仅保留日志
  `D/logs/validation-geometry-tracks.log`。此前 4 passed/1 failed 是 fixture 错误，不是工程
  门禁误报。
- 队列 a4 日志 `D/logs/queue-service-resume-a4.log`；infer 脚本 SHA 缓存隔离旧 2px NPZ。
  a3 filtered 12/100 **valid**、MV 12/7000 完成（PSNR/LPIPS 优于 VGGT、SSIM 更低），但
  `raw_p90_within_4px=false`，**不是原始几何/胜者结论**；见 §5.1.3。
- 每帧保留率/覆盖/原始误差仍需逐帧报告；4px 前瞻估计 `64.62%–91.72%` 只是筛选前估计，
  实际以新 meta 为准；必须明确区分 2px 历史试次与 4px 新试次。

#### 5.1.3 filtered MV gk12/100/7000 实测（4px；100-step valid，7k 完成）

这是 **filtered MV** 的 12-view 100/7000-step 结果，不是原始 MV 几何通过，也不是最终胜者
结论；MV 7000 完成但必须与 VGGT 逐项读取。

| 项 | 值 |
|---|---|
| run | `D/runs/golden-kitchen-mv-12-100-a3` |
| 输入/划分 | 同 12 张冻结输入、同 split；seed=42，内部 n_ref=4 |
| 注册 / 验证 | 12/12 注册；验证 sparse **3/3**（`00.png`/`08.png`/`24.png`） |
| degradation | 无 |
| `photometric_step` | 99 |
| PSNR / SSIM / LPIPS | **14.80799421** / **0.35611949** / **0.72488566** |
| 总耗时 / training | **79.269 s** / **17.44 s** |
| 训练器峰值 / gaussians | **544.06 MiB（训练器自报，非整试次 GPU 峰）** / **423,582** |
| NPZ 原始→保留 / 去除 | 506,723 → **423,582**；去除 83,141 |
| 保留率 | **83.5924%** |
| 逐帧统计 | `D/queue/jobs/golden-kitchen-mv-12-100/sparse-input-v12-seed42-infer16a62d7900ba66dbb480c32be5488486db48b405d8b0d3ffa6e5ba9fbccf822f.json` 的 `geometry_filter` / per-view filter 字段 |
| algorithm | `per_view_fixed_4px_reprojection_consistency` |
| `raw_p90_within_4px` | **false**（原始几何未通过，不能宣称） |
| MV 前向 / 模型加载 | 1.825 s / 17.599 s |
| torch 峰（MV 前向，非全流程） | 3,240 MiB |
| 队列/算法 | 队列 a4，日志 `logs/queue-service-resume-a4.log`；infer `16a62d79...`、exporter `db998d23...`、queue `2cb10503...` |
| 状态 | 100-step 队列验收 **valid**；7000-step 已完成（见下表），12 视图无 OOM、无 8 视图回退 |

7000-step MV：

| 项 | 值 |
|---|---|
| run / attempt | `D/runs/golden-kitchen-mv-12-7000` / `golden-kitchen-mv-12-7000-a1` |
| 对齐的 VGGT run | `D/runs/golden-kitchen-vggt-12-7000`（`--vggt-run` 同划分；val 3/3，step6999） |
| PSNR / SSIM / LPIPS | **13.99732685** / **0.26574668** / **0.59007754** |
| 总耗时 / training | **251.701 s** / **186.509 s** |
| 训练器峰值 / gaussians | **1,147.99 MiB（非整试次 GPU 峰）** / **698,954** |
| 几何类型 | `filtered_mv_geometry`；`raw_p90_within_4px=false` |
| 状态 | 完成；12 视图无 OOM、无需 8 视图回退 |

必须与早先 2px invalid 的 `D/runs/golden-kitchen-mv-12-100-a2` 区分：本表 a3 使用真实
4px exporter 规则，保留 423,582 点、保留率 83.5924%；原始 `raw_p90_within_4px=false`，
不能把 filtered MV 写成原始 MV 几何通过。MV 7000 的 PSNR/LPIPS 优于 VGGT、SSIM 更低，
不做胜者结论；训练器峰值不是整试次 GPU 峰，跨设备不可比。

### 5.2 RTX 4090 实测：golden-kitchen VGGT 12-view 100/7000-step

这是 **VGGT 实测，不是 MV-DUSt3R+ 结果**；所有数字只用于 4090 独立记录，不与 A100 混用。

| 项 | 100-step | 7000-step |
|---|---|---|
| 路径 | `D/runs/golden-kitchen-vggt-12-100` | `D/runs/golden-kitchen-vggt-12-7000` |
| `photometric_step` / `split` | 99 / `val` | 6999 / `val` |
| 注册 / 验证 | 12/12 / 3/3 | 12/12 / 3/3 |
| 验证源 | `00.png`、`08.png`、`24.png` | 同左 |
| PSNR | 12.52634239 | 12.72421551 |
| SSIM | 0.32173379 | 0.32034721 |
| LPIPS | 0.72369333 | 0.67536577 |
| 总耗时 / training | 53.659 s / 18.265 s | 204.304 s / 175.9 s |
| gsplat 训练峰值（`peak_vram_mb`） | 220.52 MiB | 806.38 MiB |
| `gaussian_count` | 100,000 | 496,136 |
| degradation | 无（未降级） | 无（`degradation` 文件不存在） |

两次运行的 `train_source_ids`、`validation_source_ids` 与 `image_to_source_id` 全部一致。
`playground` 12-view 与 8-view 100-step 均已训练但验收无效，见 §5.2.1/§5.2.2；后续 7k 均已
停止。4090 的耗时与训练峰值只用于 4090 内部比较，不与 A100 的耗时/geometry 峰值混用。

元数据限制：golden 12-view 与 8-view 各跑的 `benchmark.scene_id` 都是原始输入目录名
`images`；playground 12-view 与 8-view 100-step 的 legacy `benchmark.scene_id` 都是 `80`
（输入 `D/data/playground/80`），`depth=1.5` 诊断的 legacy `scene_id` 是 `playground`。
报告以明确输入路径和 run 名（各表路径）识别，不按 `scene_id` 回写或改写历史；后续脚本会
修正显式 scene-id。

#### 5.2.1 playground 12-view 100-step（已训练，但无效）

该试次**不是“未运行”**：已产生 `metrics.json`，但因验证帧稀疏点覆盖不足且发生降级，
不能作为无降级有效基线，7k 预排已停止。首轮为 non-BA VGGT `conf_thres_value=5.0` 的
`empty_sparse`，随后 BA 回退。

| 项 | 值 |
|---|---|
| 路径 | `D/runs/playground-vggt-12-100` |
| 输入 | `D/data/playground/80` |
| legacy `benchmark.scene_id` | `80` |
| `photometric_step` / `split` | 99 / `val` |
| PSNR | 11.2172494 |
| SSIM | 0.4706715 |
| LPIPS | 0.8608133 |
| 总耗时 / training | 74.616 s / 11.604 s |
| gsplat 训练峰值（`peak_vram_mb`） | 145.45 MiB |
| `gaussian_count` | 2,285 |
| 位姿注册 | 12/12 有 pose |
| 验证注册 | 2 张验证帧中 1 张有 sparse 3D 点；`validation_registration_rate=0.5` |
| degradation | 首轮 non-BA VGGT `conf_thres_value=5.0` `empty_sparse`，回退 BA 后 `degradation.json` 存在 |
| 结论 | **已训练但无效**，不能写成未运行或无降级有效基线；7k 预排已停止、未执行；run 保留 |

#### 5.2.2 playground 8-view 100-step（已训练，但无效）

该试次同样**不是“未运行”**：已产生 `metrics`；虽然选中的 1/1 验证帧有 sparse 3D 点、
覆盖率 1.0，但初始 non-BA VGGT `conf_thres_value=5.0` 为 `empty_sparse`、BA fallback 且
`degradation.json` 存在，高斯仅 162，不能作为无降级有效基线。

| 项 | 值 |
|---|---|
| 路径 | `D/runs/playground-vggt-8-100` |
| legacy `benchmark.scene_id` | `80` |
| `photometric_step` / `split` | 99 / `val` |
| PSNR | 10.7967796 |
| SSIM | 0.5181594 |
| LPIPS | 0.8395259 |
| 总耗时 / training | 65.739 s / 11.699 s |
| 位姿注册 | 8/8 |
| 验证注册 | 选中的 1/1 帧有 sparse 3D 点；覆盖率 1.0 |
| degradation | 初始 non-BA VGGT `conf_thres_value=5.0` `empty_sparse`，BA fallback 后 `degradation.json` 存在 |
| `gaussian_count` | 162 |
| 结论 | **已训练但无效**；8/7k 预排未继续；run 与 12-view 同保留，不写成未运行 |

#### 5.2.3 golden-kitchen 8-view 备用基线（100/7000-step，有效）

8-view 备用基线通过无降级/覆盖检查；它不是 MV 结果，也不与 12-view 或 A100 数值混比。

| 项 | 100-step | 7000-step |
|---|---|---|
| 路径 | `D/runs/golden-kitchen-vggt-8-100` | `D/runs/golden-kitchen-vggt-8-7000` |
| `photometric_step` / `split` | 99 / `val` | 6999 / `val` |
| seed | 42 | 42 |
| 注册 / 验证 | 8/8 / 2/2 | 8/8 / 2/2 |
| 验证源 | `00.png`、`24.png` | 同左 |
| PSNR | 12.8961558 | 12.3303003 |
| SSIM | 0.28318496 | 0.3126535 |
| LPIPS | 0.69227573 | 0.6990851 |
| 总耗时 / training | 39.253 s / 13.862 s | 216.472 s / 189.354 s |
| gsplat 训练峰值（`peak_vram_mb`） | 220.52 MiB | 637.20 MiB |
| `gaussian_count` | 100,000 | 390,312 |
| degradation | 无（未降级） | 无（未降级） |

两跑的 `benchmark.scene_id` 都是原始输入目录名 `images`；报告以输入路径/run 名识别真实
场景，不改写历史。8-view 是备用基线，不能替代 §5.2 的 12-view，也不能充作 A100 80-view gate。

#### 5.2.4 playground 12-view `depth=1.5` 诊断（100-step，仍无效）

该诊断复用原批准 `fast-depth15` 的 `vggt_depth_confidence=1.5`，但不是 A100 正式候选；
`geometry.log` 证实 non-BA 真实传入 1.5 后仍 `empty_sparse`，随后 BA fallback。7k 严格停止，
诊断证据不替代 A100 候选结论，也不能充作 A100 80-view gate。

| 项 | 值 |
|---|---|
| 路径 | `D/runs/playground-vggt-depth15-12-100` |
| legacy `benchmark.scene_id` | `playground` |
| 关键参数 | `vggt_depth_confidence=1.5`；non-BA |
| `photometric_step` / `split` | 99 / `val` |
| PSNR | 11.2173467 |
| SSIM | 0.4706529 |
| LPIPS | 0.8607867 |
| 总耗时 / training | 74.767 s / 12.507 s |
| gsplat 训练峰值（`peak_vram_mb`） | 145.45 MiB |
| `gaussian_count` | 2,285 |
| 位姿注册 | 12/12 有 pose |
| 验证注册 | sparse 1/2；`validation_registration_rate=0.5` |
| geometry | `geometry.log`：non-BA conf=1.5 仍 `empty_sparse`；BA fallback |
| 7k | **严格停止**，未执行 |
| 结论 | **仍无效**；诊断证据不替代 A100 候选结论，不充作 A100 80-view gate |

##### 前向统计与 converter 诊断

同一 playground 12 图、同 seed/模型的前向统计（`N=3,219,888` 个 confidence）：

| 项 | 值 |
|---|---|
| confidence 有限性 | 全部有限 |
| min / p01 / p10 / p50 | 1.0 / 1.0 / 1.0 / 1.0 |
| p90 | 1.00258279 |
| p99 | 1.10112146 |
| max | 1.21213818 |
| `>=5.0` / `>=1.5` 像素数 | 0 / 0 |
| `>=1.1` 像素数 | 33,788 |
| depth | 全部有限且 >0 |
| 外参 / 内参 | 有限 |

因此 non-BA `empty_sparse` 的直接原因是**这次前向输出在 5.0 与 1.5 两个阈值下没有任何
像素**；这是本次输出的统计证据，不是对几何质量作无证据断言。

##### FP32 单次控制诊断

同 12 图、同 seed/模型的 FP32 单次控制（路径 `D/diagnostics/playground-fp32stats`，日志
`D/logs/fp32-stats.log`）与 BF16 统计对照：

| 项 | FP32 | BF16 |
|---|---|---|
| p90 | 1.00291586 | 1.00258279 |
| p99 | 1.10443834 | 1.10112146 |
| max | 1.21743739 | 1.21213818 |
| `>=1.1` 像素数 | 39,267 | 33,788 |
| `>=1.5` / `>=5.0` 像素数 | 0 / 0 | 0 / 0 |

更高精度也未解决本例的 1.5 空点；**不支持“单纯 BF16 舍入导致空稀疏”的解释**，也不据此
推断全部原因。上游 demo 启动时会先打印设备默认 bfloat16，但诊断 wrapper 在调用 `run_VGGT`
时显式传 `torch.float32`；已独立核验该 autocast 配置下 matmul 输出为 `torch.float32`。

统计诊断的后续 converter 曾因独立诊断脚本提前导入不兼容的系统 `pycolmap` 报
`Image has no id`；正常 pipeline 正确加载 `.compat/pycolmap310`，这不是原 VGGT 试次的故障，
统计本身已写出，导入顺序已修正；`depth=1.1` 结果见 §5.2.5。

#### 5.2.5 playground `depth=1.1` 几何诊断（点已写出，覆盖不足，训练未运行）

修正导入顺序后，同一 12 图、同 seed/模型前向的 `depth=1.1` 几何诊断成功写出
**33,788 个有限 sparse 点**（BF16 统计 `>=1.1` 亦为 33,788；FP32 单次控制为 39,267，但
`>=1.5` 仍为 0），所有转换输入/输出均为 33,788 且有限。路径：
`D/diagnostics/playground-depth11stats`。

但两张验证图覆盖不足：第一张 `01477833684731883598_cam04.png` 在 `>=1.1` 下 **0 像素**，
第二张为 3,719 像素。逐帧 `>=1.1` 为：第 1–7 帧均 0；第 8/9/10/11/12 帧依次
2,656、8,528、3,719、10,450、8,435；其中第 10 帧是另一张验证图。因此预排训练被明确拒绝，
`depth11/100` 与 7k 均未运行，不能声称 `depth=1.1` 达成完整覆盖。

| 项 | 值 |
|---|---|
| 诊断路径 | `D/diagnostics/playground-depth11stats` |
| sparse 点数 | 33,788（全部有限） |
| 转换输入/输出 | 均为 33,788 且有限 |
| 验证图 1（`>=1.1`） | `01477833684731883598_cam04.png`：0 像素 |
| 验证图 2（`>=1.1`） | 3,719 像素 |
| 训练 | 预排前拒绝；`depth11/100`、7k 均未运行 |
| 结论 | 点已写出但覆盖不足；不能作为完整覆盖诊断或 A100 80-view gate |

`depth=1.0` 下界探索结果见 §5.2.6；它取消 confidence filtering，不能据此宣称几何可信或原
基线通过。

#### 5.2.6 playground `depth=1.0` 低置信边界探索（100/7000-step 通过运行完整性，非几何质量证明）

**醒目：`depth=1.0` 取消置信过滤，是低置信边界探索，绝非默认 baseline，也不是 A100 gate/
晋级。** 本轮只证明运行完整性，不证明几何质量。

统计诊断路径 `D/diagnostics/playground-depth10stats`：3,219,888 个像素全部过 `>=1.0` 阈值；
随机限制后 converter 输入/输出均为 100,000 且坐标全部有限。两张验证图：

| 项 | 值 |
|---|---|
| 验证图 1 max confidence | 1.0424715 |
| 验证图 1 `>1.0` / `>=1.1` 像素 | 32,435 / 0 |
| 验证图 2 max confidence | 1.1814458 |
| 验证图 2 `>1.0` / `>=1.1` 像素 | 95,925 / 3,719 |
| 诊断路径 | `D/diagnostics/playground-depth10stats` |

`depth10/12/100` 与 `depth10/12/7000` 均已完成，同源同划分：

| 项 | 100-step | 7000-step |
|---|---|---|
| 路径 | `D/runs/playground-vggt-depth10-12-100` | `D/runs/playground-vggt-depth10-12-7000` |
| `photometric_step` | 99 | 6999 |
| 位姿 / 验证 | 12/12 有 pose；sparse 2/2 | 12/12 有 pose；sparse 2/2 |
| degradation | 无 | 无 |
| PSNR | 11.65375233 | 9.49059057 |
| SSIM | 0.45957473 | 0.29996634 |
| LPIPS | 0.82356814 | 0.62365964 |
| 总耗时 / training | 41.400 s / 12.672 s | 211.232 s / 180.747 s |
| 训练峰值（`peak_vram_mb`） | 245.58 MiB | 1,913.60 MiB |
| `gaussian_count` | 100,000 | 1,121,355 |

这仅表示**本轮运行完整性门禁通过，不是几何质量证明**；`depth=1.0` 完全取消 confidence
filtering，不能据此宣称几何可信、原基线通过或可作 A100 80-view gate。7k 结果也不改变这一
低置信边界属性。

性能解释边界：4090 上已完成的 golden 12-view 100/7k、8-view 备用基线 100/7k、
playground 12/8-view 100-step、`depth=1.5` 诊断与 `depth10/12/100/7000` 共九跑（不含随后完成的 MV 100/7000），和 MV
权重下载、MV 依赖安装在同一主机并行；GPU 由独立锁串行，但 CPU/磁盘/网络并非空闲隔离。
因此 53.659/204.304/39.253/216.472/74.616/65.739/74.767/41.400/211.232 s 总耗时与
18.265/175.9/13.862/189.354/11.604/11.699/12.507/12.672/180.747 s training 不能当作空闲
基准或跨设备校准值。表内 `gsplat 训练峰值` 是 `metrics.json` 的 `peak_vram_mb`（训练器自报），
不是整 trial/设备级峰值，也不能与 A100 的 geometry 进程树峰值横比。

**4090 80 帧显存风险（风险，不是已发生）**：A100 两条 80 帧试次的整 trial 几何峰值为
36,538/36,456 MiB（约 36.5k MiB），高于 4090 的 24,564 MiB。这构成 4090 跑同类 80 帧
VGGT/几何路径的 OOM 风险；但驱动、分配器、阶段和实际输入不同，不能仅据 A100 峰值断言
4090 必然 OOM，也不能据此声称已降帧或已改配置。是否 OOM 以 4090 实际日志为准。

## 6. 未评估与限制

- `ba_ratio` 豁免依赖 `resources.phase_gpu.geometry.peak_owned_mib`；该值是 trial 进程树
  在 geometry 阶段的峰值（含 VGGT），不是设备级。A100 当前 GPU 队列独占且未出现 foreign
  GPU PID，但 4090 等待期间先有 8 条低优先级 VGGT 权重分片传输（7/8 完成后转 4 条续传，
  现已完整重组并通过 SHA-256），不能把全部试次称为无干扰独占；“几何峰值降到基线 0.90
  以下即可放宽耗时门禁”只在基线与候选同口径时成立；当前候选的主要判定仍应按
  `total_seconds` 与 `mapping_seconds` 读。
- 计时解释边界：为缩短 4090 等待，先经 8 条 `ionice`/`nice` 低优先级分片从 A100 已存
  VGGT 权重传往 4090（7/8 完成，第 8 条偏慢）；仅停止我方传输协调与该慢连接，保留已传
  前缀，剩余部分改为 4 条低优先级分片续传。A100 GPU 队列未改、无外部 GPU 任务，但并行
  网络/磁盘读取可能影响这一时段 CPU/IO 与试次耗时。因此该时段的 `total_seconds`、
  `mapping_seconds` 和采样峰值只能按同等条件下的相对值解释，不能宣称所有试次“无干扰独占”；
  接收端完整重组后的 VGGT SHA-256 已通过（`f164acf6...`）；`MVDp_s2.pth` 也已下载完成
  （SHA-256 `418118dc...`）；MV 环境随后已就绪（见 §5.1），MV filtered 12/100/7000 已完成。
- 显存口径：`metrics.json.peak_vram_mb` 是 gsplat 训练器自报；`resources/*.json` 的
  `peak_owned_gpu_mib_sampled` 是 supervisor 按 trial 进程树（非整卡）采样的峰值，
  geometry 阶段包含 VGGT。两者不是同一口径：`delivery_area` FAST/BALANCED 的训练器峰值
  为 1,250/1,937 MiB，而几何峰值为 36,538/28,018 MiB；`playground` 两条 80 帧试次的几何
  峰值均为 36,456 MiB。此前把采样值解释为“设备级”不成立；它们只能作为相应 trial 进程树
  在 geometry 阶段的采样上限/风险信号，不能证明整卡峰值或已接近真实 OOM 边界。是否导致
  4090 OOM 需同输入、同阶段的控制实验，不能仅凭这些采样值断言。**本地与 A100 stage 的
  `scripts/a100_large_study.py` 均已修正**：`peak_mib` 只以 supervisor 的整试次进程树峰值
  为证据（scalar 或 phase 最大值），并与 trainer `peak_vram_mb` 取大；缺 `resources` 峰值时
  gate 记 `gpu_headroom_missing` 并失败。A100 已通过 SHA 校验后原子安装该脚本，新 SHA-256
  `c9f4a2ffa1aef42fcb3df1892d4d2e965609a1c59b5e0ca003718ec77714b461`；A100 本批已结束，
  旧试次不追认新 gate；本批候选/汇总记录按实际进程与 §4.1 读取，复跑需用该 gate。表已分列
  `gsplat 峰值` 与 `几何峰值`。
- `delivery_area` 的 QUALITY 路由存在未定根的全局对齐异常：160 帧 `pose_ate=2.0432 m`、
  旋转 146.57°，250 帧独立复核 `pose_ate=1.9332 m`、scale 0.3967，仅 0.4% 相机在 2 cm 内。
  两者的 photometric 指标是各自重建内部的一致性，不等于全局几何正确；在定位根因前，
  不应把 delivery_area QUALITY 的 PSNR/LPIPS 与其它场景或 80 帧 BALANCED 直接比“质量”。
- `CHANGELOG.md` 与 `VERSION` 未改动：本批改动是实验工具与文档，不涉及用户可见契约，
  也无发布动作；若后续把驱动/下载器纳入常规发布，再按 `scripts/bump-version.mjs` 走版本流程。
- A100 全局截止边界：`/home/loch/orchestrate.sh` 对每场景 `baselines` 12h、`candidates`
  10h、`confirm` 6h 分别重置，不能保证首启动起算的 30h 全局上限（§3.1）。绝对截止守护已
  启动并核实：PID 167426、日志 `D/logs/deadline-guard.log` 首行 `guard_ready`、root PID
  22826、start ticks 869777、deadline epoch 1795985838；提前结束则守护退出，到期只对匹配
  PID+starttime 的子树操作，异常时恢复被暂停的进程。**截止分支尚未实际触发，不能声称终止
  效果已验证。**
- 双卡调度：A100 继续既定 14 条基线与候选；4090 独立提前跑同设备 VGGT/MV 对照
  （8/12 视图），不再等待 A14 基线或某个候选筛选完成。4090 的提前结果只作同设备对照/预筛，
  最终合并、候选晋级与默认值结论仍由 A 的既定门禁决定。4090 当前已完成
  golden-kitchen VGGT 12-view 100/7000-step 与 8-view 备用基线 100/7000-step（8-view 有效，
  不是 MV 结果）；playground 12-view/8-view 100-step 均已训练但验收无效（含降级；
  §5.2.1/§5.2.2），后续 7k 均停止；`depth=1.5` 12-view 诊断已跑仍无效、7k 严格停止
  （§5.2.4）；同 12 图 FP32 控制 `>=1.5` 仍为 0，不支持单纯 BF16 舍入导致空稀疏。
  `depth=1.1` 几何诊断写出 33,788 个有限点，但验证图 1 在 `>=1.1` 下为 0、
  训练前阻断，`depth11/100` 与 7k 未运行（§5.2.5）；`depth=1.0` 低置信边界 100/7000-step
  均通过运行完整性门禁（非几何质量证明），但它接受置信度 floor、等价取消 confidence
  filtering，不是默认基线或 A100 80-view 晋级。MV 首次真实 gk12/100 推理在
  `inference_mv → model.forward` 报 `No. of reference views should be > 1 if m_ref_flag is
  True`（非 OOM），队列 exit 5，attempt 保留在
  `D/queue/attempts/golden-kitchen-mv-12-100-a1`。根因修复已本地验证并 SHA 部署
  （`m_ref_flag=True`、`n_ref=4` strict 加载；infer SHA `1dc10e01...`），`a2` 推理成功产出
  NPZ（506,723 点、total 31.7 s、torch 峰值 3,240 MiB），但 `export_geometry` 因首图重投影
  p90=4.789 px 拒绝（原始 4 px 门禁），MV gsplat 未开始、无 MV 对照结果（§5.1.1）。另 playground
  depth10/12、默认 8-view 与 golden-kitchen 前 4 图的 MV 纯模型 raw forward 均完成（分别
  602,112、401,408、200,704 坐标/置信度全有限），但仅原始前向，未估相机/未导出/未训练/
  未对照；默认 8-view 对应 VGGT 来源 run 降级无效，不能作为匹配基线。早先 a2 采用错误 2px
  的 100-step 因 validation 0/3 判 invalid（导出二进制 num_points2D=num_points3D=0）；a3
  filtered MV 12/100 已通过队列验收：12/12 注册、验证 3/3、PSNR 14.80799421、retained
  423,582/83.5924%、`raw_p90_within_4px=false`；MV 12/7000 已完成
  （13.99732685/0.26574668/0.59007754），PSNR/LPIPS 优于 VGGT、SSIM 更低，不作胜者结论。
  不能把 filtered MV 写成原始几何通过或对照完成；4px 前瞻估计 64.62%–91.72%（旧 2px 为
  20.75%–62.36%）已被实际 83.5924% 落在区间内，但仍以新 meta 为准（§5.1.2–§5.1.3）。
  tracks 真机 pycolmap 4.2 定向 + binary 重载 5 passed / 0.31 s（首次 fixture `z=2.5` 漏除
  深度，修正测试后通过；临时测试目录已删，仅保留 `D/logs/validation-geometry-tracks.log`）；
  a4 日志显示 gk MV 已验收并通过 7000-step；但 `raw_p90_within_4px=false`，**不能宣称原始
  MV 几何或胜者比较完成**（§5.1.3）。
  §5.1 的准备/运行状态是 24,564 MiB、驱动 580.105.08、系统 CUDA 13.0、`/root/autodl-tmp`
  100G、工作目录 `/root/autodl-tmp/rescene-mv4090`。4090/5090/503 的历史或并行结果与本次
  A100 实测分开标注，不混用。跨设备比较必须同代码、同数据、同环境锁、同步数校准；4090
  的 MV-DUSt3R+ 由主线程单独负责。
- 门禁设备边界：4090 的 12/8-view 100-step/7k（含已跑仍无效的 `depth=1.5` 诊断、覆盖不足
  且训练前阻断的 `depth=1.1` 诊断、`depth=1.0` 低置信边界探索）不能充作 A100 80-view
  基线或 gate；A100 的 80 帧门禁必须使用 A100 自己的基线/候选数据。`depth=1.0` 的
  100/7000-step 只通过运行完整性门禁，且取消 confidence filtering，不是几何质量证明、
  默认基线或 A100 80-view 晋级。
- 4090 计时边界：已完成的 golden 12-view 100/7k、8-view 备用基线 100/7k、playground
  12/8-view 100-step、`depth=1.5` 诊断与 `depth10/12/100/7000` 共九跑（不含随后完成的 MV 100/7000），和 MV 权重下载、MV
  依赖安装在同一主机并行；GPU 由独立锁串行，但 CPU/磁盘/网络并非空闲隔离。§5.2–§5.2.6 的
  53.659/204.304/39.253/216.472/74.616/65.739/74.767/41.400/211.232 s 总耗时与
  18.265/175.9/13.862/189.354/11.604/11.699/12.507/12.672/180.747 s training 不能视为空闲
  或校准基准。表内 `gsplat 训练峰值` 是 `metrics.json` 的 `peak_vram_mb`（训练器自报），不是
  整 trial/设备级峰值，不能与 A100 的 geometry 进程树峰值横比。
- 官方 F1 依赖 `third_party/multi-view-evaluation/build/ETH3DMultiViewEvaluation`
  与 `rig_scan_eval/scan_alignment.mlp`；缺失时写 `available=false`。
- 默认 `ProfileConfig` 未被修改；晋级建议只在门禁通过后写入结论。
- FAST 臂在 rig 场景上的验证门禁不可满足，候选对比只在 BALANCED / QUALITY 两个方向上有效。
- **官方 F1 与对齐的关系已核实到“假设 + 证据”，不是已证明的因果**：`evaluate_run` 用相机
  中心/旋转的 similarity transform 把点云对齐到参考，再以 2 cm 阈值调用官方评估器；ATE 是
  相机中心残差，不是点云残差，ATE > 2 cm 本身不能证明 F1 全部由对齐造成。`terrains` 250 的
  只读阈值扫描（0.02→0.2 m）F1 从 0.000431 升到 0.285283，支持“低频全局偏移主导 2 cm F1”；
  但 0.2 m 时 F1 仍只有 0.285，说明几何完整性也有限。`delivery_area` 160/250 的全局对齐
  已失败，其 F1 不能反推几何密度。统一口径：F1 是弱信号，需与 ATE、尺度、阈值扫描一起读；
  若要用于门禁，应放宽阈值或先做点云级配准，这属于口径变更，未擅自执行。
- rig 序列上的位姿误差偏大：`terrains` BALANCED 与 ETH3D 参考模型 sim3 对齐后
  `pose_ate=0.101`、`pose_rotation_error=20.14°`；QUALITY 250 为 0.0922/9.23°。
  4 相机 rig 的刚体相对位姿未在 VGGT 中约束，逐帧自由位姿的旋转残差因此显著；该数字
  只作观测记录，不作质量结论。
- 本轮 A100 上 `pytorch3d 0.7.8` 的扩展编译失败（编译期检到的 PyTorch 为 cu124，
  训练 venv 为 `2.12.0+cu130`；`p3d-build.log` 原文已保留），未再尝试 CPU-only 构建；
  B 的 `MVDp_s2.pth`（7.9 GB）分块下载持续速率跌至约 1 KB/s 并频繁 `curl: (56)` 连接重置，
  因此 **A100 的 B 记为 blocked**，保留 `p3d-build.log` 与 `weights-fetch.log` 作为证据；
  4090 上同一 `MVDp_s2.pth` 已另行下载完成（见 §5.1），`a2` 推理产出 NPZ，但 export 拒绝，
  仍无可用 MV gsplat/对照结果。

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
**注意：本轮 A100 实跑不是上面的单进程 `--deadline-hours 30`。** `/home/loch/orchestrate.sh`
按场景分别使用 12h/10h/6h，会重置；绝对截止由 §3.1 的一次性守护负责，截止分支尚未触发。
复现若要求全局 30h，不得只依赖这组逐段命令的 deadline 参数。
单条试次的独立复核：`runs/<trial>/metrics.json`、`colmap-phases.json`、
`evaluation/official.json`（非 QUALITY 为 `--pose-only`）。

## 8. 双设备结果与门禁汇总（最终态）

本节只汇总本轮实际产物；A100 与 4090 是两台独立设备，未做同代码、同数据、同环境锁、同一步数
的跨设备校准，**不混合排名、不合并峰值、不引用旧 ETA**。

### 8.1 设备、数据与证据边界

| 设备 | 本轮用途 | 数据/代码 | 证据边界 |
|---|---|---|---|
| A100-PCIE-40GB | ETH3D 四场景 14 条基线、6 条候选评估、官方位姿/F1 | `eth3d/ready/<scene>/{80,160,250}` + `frozen.json`；stage `rescene-stage-b979710`；`environment-lock.json` | 只与 A100 同环境结果比较；GPU 0 MiB/0% 于 02:47 UTC 结束核对，`/home/loch` 余 88 GB |
| RTX 4090 24 GB | golden-kitchen VGGT/MV 12-view、8-view 备用与 playground 诊断 | 4090 本地冻结图/同 split；`D/runs/*`、`D/queue/*`、`D/logs/*` | 独立设备/独立 venv；只做同设备配对，不与 A100 混算 |
| 5090/503（历史） | 历史质量研究引用 | 历史工作区 | 只作趋势参考；无本轮同环境复跑，不进本轮门禁 |
| 模拟 API/手工拼接 | — | — | **本报告未把任何模拟 API 输出写入实测表或门禁**；未观测项保留 `—`/`unavailable` |

A100 的“valid”同时受 photometric、注册、冻结验证覆盖与官方 F1 口径约束；4090 的
`metrics.json` 只说明该 run 内部训练/验证，不等于跨设备质量结论。`peak_vram_mb` 是训练器自报，
`resources/*.json` 的 `peak_owned_gpu_mib_sampled` 是 trial 进程树采样；两者都不是整卡设备峰值，
不能与另一设备的数值横比。

### 8.2 A100：14 条基线终态、候选零通过

- 产物：`/home/loch/rescene-data/a100-large-v1/summary-baseline.md`、
  `summary-candidate.md`、`specs/`、`runs/<trial>/`；逐试次状态在 `runs/plan-status/`。
- 运行：`/home/loch/orchestrate.sh`（单实例 `.gpu.lock`）调用
  `scripts/a100_large_study.py --run` / `--evaluate` / `--summarize`；02:47 UTC 只读核对无
  supervisor/`colmap_runner`/`gsplat_runner` 试次进程，`.gpu.lock` 无持有者
  （`lslocks`/`fuser` 均空），`plan confirm` 输出 `no candidate passed its gates`。
- 14 条终态分类（最终门禁口径）：**4 valid / 1 degraded invalid / 6 algorithm failed /
  1 frozen_views_missing / 2 空位**；无 `metrics.json` 的空位不补数、不改写为通过。此处计数
  是主线程最终验收/门禁口径。原始 `summary-baseline.md` 行字段为 `valid=yes` 7、`no` 2、
  `—` 5；失败明细是 2 条 `degraded`、4 条 `command failed (1)`、1 条 `frozen_views_missing`
  （另 2 条空位无 metrics）。两者口径不同，本报告同时保留、互不改写；逐行原始字段以该文件
  为准，门禁结论以 §4.1/§8.5 为准。
- 官方 F1：`terrains` QUALITY 250 `point_fscore=0.000431`、BALANCED `0.008647`；
  `delivery_area` QUALITY 160/250 均为 **0.0**（Q250 已 `available=true`，accuracy/completeness
  均 0；Q160 的 0.02/0.2/1.0/2.0 m 四档扫描均为 0，Q250 未做四档扫描）；`playground`
  QUALITY 250 为 0.016477。
  `delivery_area` QUALITY 160/250 分别有 `pose_ate=2.0432 m`/`1.9332 m` 的全局对齐异常；
  F1=0 与低 PSNR **不能证明“全部由对齐误差造成”**，只能记为“对齐/配准/覆盖/几何均可能
  贡献”的未定根问题。
- 关键单条：`delivery_area` QUALITY 250 于 02:00 CST 落地，PSNR **21.9373**、
  SSIM 0.8529、LPIPS 0.3162，250/250 注册、8/8 验证，total 3347.5 s、mapping 707.2 s、
  dense 437,813 点、575,872 gaussian；独立只读复核 scale 0.3967、ATE 1.9332 m、仅 0.4%
  相机在 2 cm 内。该 photometric 只证明重建内部一致性，不证明全局几何或官方 F1 可用。
- 候选：`summary-candidate.md` 的 3 个候选共 **6 条评估全部未过门禁**；
  `fast-depth15`/`quality-global` 各 2 条 `candidate_unusable`；`balanced-track64k`
  仅在 `delivery_area` 进入差值门禁，PSNR **-0.434 dB**、耗时比 **0.995**，仍失败；
  `playground` 为 `candidate_unusable`。**无候选通过，未跑 seed 43/44 与 holdout 确认**；
  门限未改写。

### 8.3 RTX 4090：golden-kitchen 配对矩阵

共同输入：golden-kitchen 同一批 12 张冻结图、同一 train/val（验证 `00.png`/`08.png`/`24.png`）、
seed 42；MV 为 `filtered_mv_geometry`（真实 4 px 规则），`raw_p90_within_4px=false`，不是原始几何通过。
12 视图无 OOM、无 8 视图回退。

| 实验 | 设备 | 产物路径 | 注册/验证 | PSNR / SSIM / LPIPS | total / training (s) | 训练器峰值 MiB / gaussians | 状态 |
|---|---|---|---:|---|---:|---:|---|
| VGGT 12-view 100 | 4090 | `D/runs/golden-kitchen-vggt-12-100` | 12/12 / 3/3 | 12.52634239 / 0.32173379 / 0.72369333 | 53.659 / 18.265 | 220.52 / 100,000 | valid；无降级 |
| MV 12-view 100 | 4090 | `D/runs/golden-kitchen-mv-12-100-a3` | 12/12 / 3/3 | 14.80799421 / 0.35611949 / 0.72488566 | 79.269 / 17.44 | 544.06 / 423,582 | filtered valid；raw_p90=false |
| VGGT 12-view 7000 | 4090 | `D/runs/golden-kitchen-vggt-12-7000` | 12/12 / 3/3 | 12.72421551 / 0.32034721 / 0.67536577 | 204.304 / 175.9 | 806.38 / 496,136 | valid；无降级 |
| MV 12-view 7000 | 4090 | `D/runs/golden-kitchen-mv-12-7000`（attempt `-a1`） | 12/12 / 3/3 | 13.99732685 / 0.26574668 / 0.59007754 | 251.701 / 186.509 | 1,147.99 / 698,954 | filtered；raw_p90=false |
| VGGT 8-view 100 / 7000（备用） | 4090 | `D/runs/golden-kitchen-vggt-8-{100,7000}` | 8/8 / 2/2 | 100: 12.8961558/0.28318496/0.69227573；7000: 12.3303003/0.3126535/0.6990851 | 39.253/13.862；216.472/189.354 | 220.52/637.20；100,000/390,312 | valid；不能替代 12-view |

配对读法：MV 100 的 PSNR/SSIM 更高、LPIPS 略高（更差）；MV 7000 的 PSNR 更高、LPIPS
更低（更好），但 SSIM 更低。**没有单一步数全胜的胜者结论**；训练器峰值不是整 trial/设备峰值，
耗时受同机下载/安装并行影响，均不得与 A100 混比。

### 8.4 RTX 4090：playground 的无效记录与低置信探索

| 实验 | 产物路径 | 结果 | 原因/限制 |
|---|---|---|---|
| VGGT 12-view 100（默认） | `D/runs/playground-vggt-12-100` | PSNR 11.2172494 / SSIM 0.4706715 / LPIPS 0.8608133；gauss 2,285 | 首轮 `empty_sparse`，BA fallback 且有 `degradation.json`；**invalid**；7k 停止 |
| VGGT 12-view 100（`depth=1.5` 诊断） | `D/runs/playground-vggt-depth15-12-100` | PSNR 11.2173467 / SSIM 0.4706529 / LPIPS 0.8607867；gauss 2,285 | 仍 `empty_sparse`+BA fallback；**invalid**；7k 严格停止 |
| VGGT 8-view 100 | `D/runs/playground-vggt-8-100` | PSNR 10.7967796 / SSIM 0.5181594 / LPIPS 0.8395259；gauss 162 | 降级/稀疏不足；**invalid**；8/7k 未继续，不能作为匹配基线 |
| VGGT 12-view `depth=1.0` 100/7000 | `D/runs/playground-vggt-depth10-12-100` / `...-7000` | 100: 11.65375233/0.45957473/0.82356814；7000: 9.49059057/0.29996634/0.62365964 | 12/12 pose、sparse 2/2、无降级；**仅运行完整性，不是几何质量/默认/A100 gate** |
| MV 12-view `depth10` 100 | `D/queue/attempts/playground-mv-depth10-12-100-a1`（保留）；日志 `.../logs/02-mv-infer.log` | **无可比 metrics**；view 6 选中 5 点、4px 后保留 0（**0.00%**）；其余整批选中点数无 NPZ/meta 产物可审计；exit **5**；attempt 状态 **failed**、`oom_detected` 无 | 过滤后有效视图不足，队列正确拒绝；**不训练、不对比、不算通过** |
| MV 纯前向（诊断） | `D/diagnostics/playground-mv-depth10-12-raw/`、`.../playground-mv-default-8-raw/`、`.../golden-kitchen-mv-4-raw/` | 602,112 / 401,408 / 200,704 点，坐标/置信度全有限 | 仅原始网络前向；未估相机、未导出、未训练，不计对照 |

`depth=1.1` 曾写出 33,788 个有限点，但验证图 1 在 `>=1.1` 下 0 像素，训练前被拒绝，
`depth11/100` 与 7k 均未运行；`depth=1.0` 完全取消 confidence filtering，不得当作默认基线或
A100 80-view 晋级。4090 的 `playground` 12/8-view 无效记录不是“未运行”，也不能被
`depth=1.0` 的完整性通过洗白。

4090 队列状态（主线程核对）：已用 `mvdust3r_4090_queue.py --normalize-state` 将
`pg-smoke/8/mv` 的 `pending` 归一为 `blocked_8`，将 `pg-smoke/12/mv` 与
`pg-depth15-smoke/12/mv` 的 `missing` 归一为 `blocked_12`（reason：无有效 VGGT 几何基线），
并在 `run_mv_job` 增加执行前防御；本地 Ruff 通过、`tests/test_mvdust3r_4090_queue.py`
21 passed；4090 队列文件 SHA-256
`d34d5f65b9e29bcf8d289d81eae988e254c03ffc58ec71034fc8dc037c170faa`。

### 8.5 门禁与结论

- A100 候选门禁：0/3 候选通过，6/6 评估失败；`balanced-track64k` 的 `delivery_area`
  PSNR 差 `-0.434 dB` 超出 `≤0.15/0.20` 允许范围，耗时比 `0.995` 未达到 `≤0.85`；
  其余为 `candidate_unusable`。**不晋级、不改默认 `ProfileConfig`、不跑确认**。
- 4090 的 MV 结果只回答“filtered MV 在同视图/同训练步数下可运行且有指标”，不回答
  “原始 MV 几何通过”，也不回答“MV 优于 VGGT”；`raw_p90_within_4px=false` 必须与结果同时出现。
- 官方 F1 只采用 `available=true` 且 `point_metric_method=eth3d_official` 的值；
  `delivery_area` QUALITY 250 的 F1 为 **0.0**（`available=true`；accuracy/completeness 均 0），
  本身不满足门禁；`—`/未评估值不参与任何通过判断。
- 跨设备：A100/4090/历史 5090/503 的 PSNR/SSIM/LPIPS/耗时/峰值**不做合并排名**；如需跨设备
  结论，必须同代码、同数据、同环境锁、同步数重跑校准。当前结论仅为“A100 扩大了数据与吞吐
  证据，但没有候选通过；4090 filtered MV 可运行，但原始几何/胜者结论不成立”。

### 8.6 复现与产物索引

A100：`/home/loch/rescene-data/a100-large-v1/{summary-baseline.md,summary-candidate.md,plans,runs,specs,resources}`；
命令入口为 `scripts/a100_large_study.py`，官方评估复用
`scripts/evaluate_large_study.py`/`src/rescene/evaluation.py`，环境锁在归档
`environment-lock.json`。4090：`D/runs/`、`D/queue/attempts/`、`D/logs/`、
`D/diagnostics/` 为上述 run 的完整证据；MV 轨迹的 NPZ/`geometry_filter` 与
`mvdust3r-meta.json` 保留在对应 job/attempt 目录。

**最小验证命令（本轮未重跑 build/lint/tests；仅给主线程验收用）：**

```bash
# A100 终态与候选门禁（只读）
.venv/bin/python scripts/a100_large_study.py --summarize --stage baseline
.venv/bin/python scripts/a100_large_study.py --summarize --stage candidate

# A100 单条复核
jq '{psnr,ssim,lpips,registration_rate,validation_registration_rate}' \
  runs/delivery_area-quality-baseline-250/metrics.json
jq '.valid,.failures' runs/delivery_area-quality-baseline-250/trial_validation.json

# 4090 paired 复核（按 run 路径）
jq '{psnr,ssim,lpips,total_seconds,training_seconds,peak_vram_mb,gaussian_count}' \
  D/runs/golden-kitchen-mv-12-7000/metrics.json
jq '{raw_p90_within_4px,algorithm,retention}' \
  D/queue/jobs/golden-kitchen-mv-12-100/*geometry_filter*.json
```

**第三轮（2026-11-29）训练优化与算法比选：** 见 [双 GPU 路线研究](DUAL_GPU_ROUTE_STUDY.md) 的 §10。要点：
`gsplat_packed` + 4 workers 的训练优化在 4090 golden-kitchen 与 A100 delivery_area 各 3 个 seed 上全部未通过门禁（资源无收益，
seed 42/44 与 A100 seed 43 另有 LPIPS/PSNR 回退）；A100 playground 的 COLMAP 7000 恢复探针虽 80/80 注册、`final_step=6999`，
但 artifact→reference 变换近奇异、官方 F1 为 0，记 `recovery_observed=false`；4090 MV filtered 臂保留 89.21% 点，
原始点云未过 4 px。生产 `fast-vggt-v1`、`ProfileConfig` 默认与各端配置未变。数值与 gate 路径以 §10 为准，本节不复述；
完整复核（16 个配对、资源口径、复现命令）见 [VGGT 训练优化复核报告](VGGT_TRAINING_OPTIMIZATION_REPORT.md)。



# VGGT 训练优化复核报告：gsplat 打包与训练并行度

日期：2026-11-29  
状态：**不采纳**（15 个正式 seed 配对全部未通过；生产默认与 `fast-vggt-v1` 未修改）  
设备：NVIDIA GeForce RTX 4090 24 GB、NVIDIA A100-PCIE-40GB  
证据快照：[artifacts/experiments/dual-gpu-2026-11](../artifacts/experiments/dual-gpu-2026-11/README.md)（本机归档）  
研究总账：[DUAL_GPU_ROUTE_STUDY.md](DUAL_GPU_ROUTE_STUDY.md) §9–§13

## 1. 结论

- 候选“3DGS 训练器打包 + 4 个训练 worker”在 15 个正式配对（80/12 帧 6 个、160 帧 3 个、2000 px 3 个、24 帧 3 个）中全部失败：没有一个同时满足“质量非劣”与“更快或采样峰值更低”。
- 加上 §9.3 的单 seed 先行试次，共 16 个配对：**16/16 的 wall 都更慢**（+0.02% 至 +2.29%，中位 +1.29%）；16/16 的训练阶段变慢（+0.07 至 +4.09 s，中位 +2.56 s），几何与导出阶段无系统差异。
- 采样峰值由 VGGT 几何阶段决定：每个配对的 trial 采样峰值都等于 geometry 阶段的采样峰值。训练阶段自身峰值只有 1.2–2.3 GB，打包没有带来稳定下降；个别配对 −13 至 +7 GB 的峰值差来自 0.5 s 采样的相位，不构成收益或回退证据。
- 质量差值没有一致方向：7 个配对至少一项超出容差（多为 LPIPS +0.012…+0.080），也有配对明显改善（160 视图 s42 PSNR +1.24 dB、24 帧 s44 +1.78 dB）。容差接近部分场景的 seed 间波动（160 视图基线跨 seed 1.6 dB），所以这些失败不应写成“打包降低质量”，但足以阻止“非劣”声明。
- 决定：`gsplat_packed=False`、`gsplat_train_workers=None` 保持默认；`fast-vggt-v1`、`ProfileConfig`、`degraded()` 的 OOM 回退（仍会打开 `gsplat_packed`）均未修改；没有生产部署、`VERSION` 或 API/Worker/OSS 变更。重新评估条件见 §8。

## 2. 优化对象

### 2.1 生产训练路径

FAST（`fast-vggt-v1`）使用 VGGT 几何、无 BA、7000 步、1600 px、最多 80 帧、`gsplat_data_factor=1`。3DGS 由
`src/rescene/gsplat_runner.py` 启动上游 gsplat `simple_trainer`，命令行在 `src/rescene/backends.py` 中组装；
本报告的候选只改动其中两个开关。

| 开关 | 默认 | 候选 | 传递方式 | 作用域 |
|---|---|---|---|---|
| `gsplat_packed` | `False` | `True` | `--packed` | gsplat 上游的打包训练路径；具体内部实现由锁定的 gsplat 提交 `512d366b…` 决定 |
| `gsplat_train_workers` | `None`（不传） | `4` | `--train-workers 4` | DataLoader 训练 worker 数，允许 1–12 |

### 2.2 为什么测这个组合

- `ProfileConfig.degraded()`（CUDA OOM 后的唯一有界回退）会打开 `gsplat_packed`、减半帧数并加倍 `data_factor`。如果打包本身更快或更省显存，就可以把它提前作为默认，而不是等 OOM 触发。
- 候选固定 4 个训练 worker，给打包路径一个明确的主机侧上限；base 臂完全不传 `gsplat_train_workers`，使用 trainer 默认值。两臂其余参数、fixture、几何输入、seed 与步数完全相同。
- 该组合不是“打包 + 默认并行度”的消融，也不是对回退路径本身的替换；它只回答“打包 + 4 workers 是否值得成为默认”。

### 2.3 历史结论

- 2026-11-05 A100：`packed` 没有速度或显存优势，未作为默认值（[A100_OPTIMIZATION_REPORT.md](A100_OPTIMIZATION_REPORT.md)）。
- 5090 delivery F1：`packed` 7000 步耗时 +5%、PSNR 低于 FAST 中位数，淘汰（[RESCENE_5090_DELIVERY_OPTIMIZATION.md](RESCENE_5090_DELIVERY_OPTIMIZATION.md) §6）。
- 2026-11-29 §9.3 单 seed：门禁通过（PSNR +0.25 dB、LPIPS −0.028、峰值 −38 MiB、wall +1.9 s），但差值在采样噪声量级，因此按计划做三 seed 复核；§10 的复核全部失败。

## 3. 方法

### 3.1 配对设计

- 每个配对共享同一连续窗口 fixture、同一 sparse 几何、同一 seed、7000 步与同一源码提交；base/opt 的 `selection` 逐字节相同，train/val 不相交（每批 `preflight` 校验，`failures=[]`）。
- 两机使用同一 `git archive` 与各自的 `archive/environment-lock.json`；`environment.json` 的 `git_revisions` 在全部 run 中一致（gsplat `512d366b67073d77ca099ede742683c165dfc23b`，vggt `a288dd0f14786c93483e45524328726ab7b1b4ce`）。
- 100 步只作覆盖/资源证据，不作质量结论；本报告引用的 screen 均 `TRIAL_VALID`：A100 160 视图 160/160、验证 8/8（几何 63.3 s），A100 2000 px 80/80、8/8（几何 63 s），4090 24 帧 24/24、3/3。

### 3.2 门禁

`scripts/summarize_vggt_training_opt.py` 读取两 run 的 `metrics.json`（要求 `photometric_step == 6999`、`photometric_split == "val"`、同一场景、指标有限）与各自 `resources/<run>.json`（要求 `valid=true`、`gpu_samples>0`、wall/峰值正有限）。

| 条件 | 容差 |
|---|---:|
| PSNR 不低于 baseline | −0.20 dB |
| SSIM 不低于 baseline | −0.01 |
| LPIPS 不高于 baseline | +0.01 |
| 验证注册率不低于 baseline | −0.02 |
| 资源（二选一） | wall ≤ baseline **或** `peak_owned_gpu_mib_sampled` < baseline |

任何一项不满足即 `passed=false` 并返回非零；不重跑、不换窗口、不事后放宽。

### 3.3 资源与指标口径

- wall：supervisor 的 `wall_seconds`，覆盖整棵 trial 进程树；stage 计时来自 run 的 `metrics.json.timings`。
- 峰值：`peak_owned_gpu_mib_sampled`（整棵 trial 进程树、0.5 s 采样）；`phase_gpu.*.peak_owned_mib` 给出按阶段的采样峰值。`peak_vram_mb` 只是训练器口径，本报告不做跨口径比较。
- 质量：冻结光度 holdout 的 PSNR/SSIM/LPIPS 与验证注册率；不同设备不混合排名。

### 3.4 设备与环境（实测）

| 设备 | GPU | 驱动 | torch / CUDA | gsplat | Python | 平台 |
|---|---|---|---|---:|---|---|
| 4090 | RTX 4090 24,564 MiB | 580.105.08 | 2.12.0+cu130 / 13.0 | 1.6.0 | 3.11.18 | Linux 5.15.0-91-generic, glibc 2.35 |
| A100 | A100-PCIE-40GB 40,960 MiB | 580.178.04 | 2.12.0+cu130 / 13.0 | 1.6.0 | 3.11.17 | Linux 6.12.107, glibc 2.41 |

### 3.5 轮次

| 轮次 | 批次 | 源码提交 | 设备 / 场景 / 视图 | 分辨率 | seed | 性质 |
|---|---|---|---|---|---|---|
| §9.3 pilot | `dual-route-20261129T062034Z-af7fe330d260` | `af7fe330d260` | 4090 golden-kitchen / 12 | 1600 px | 42 | 单 seed 先行试次 |
| §10 第三轮 | `dual-route-20261129T072946Z-87203453cfc3` | `87203453cfc3` | 4090 golden-kitchen / 12；A100 delivery_area / 80 | 1600 px | 42/43/44 | 正式配对（6 个） |
| §12 第四轮 | `dual-route-20261129T093301-9022d7709652` | `9022d7709652` | A100 delivery_area / 160 | 1600 px | 42/43/44 | 正式配对（3 个） |
| §13 第五轮 | `dual-route-20261129T101020Z-9c16213b0184` | `9c16213b0184` | A100 delivery_area / 80；4090 golden-kitchen / 24 | A100 2000 px；4090 1600 px | 42/43/44 | 正式配对（6 个） |

完整提交：`af7fe330d2601a373bf43e1cda575c98ebee508c`、`87203453cfc342c98516d1b729e69f533f422496`、
`9022d7709652fe75c7e3456ce6be73054464f6f6`、`9c16213b0184419e1849b98bbeba322de447b0d6`。

## 4. 结果

### 4.1 4090（golden-kitchen，1600 px，7000 步）

| 视图 | seed | wall base→opt | Δwall | Δ训练阶段 | 采样峰值 base→opt MiB | ΔPSNR | ΔSSIM | ΔLPIPS | 门禁 |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 12 | 42（pilot） | 218.3→220.3 s | +0.89% | +3.11 s | 15,400→15,362 | +0.251 | −0.0084 | −0.0282 | pass |
| 12 | 42 | 216.4→217.2 s | +0.35% | +1.97 s | 15,370→15,362 | −0.023 | −0.0059 | **+0.0126** | fail：LPIPS |
| 12 | 43 | 214.9→215.1 s | +0.10% | +0.07 s | 15,400→15,478 | +0.128 | −0.0013 | +0.0011 | fail：资源 |
| 12 | 44 | 213.8→217.3 s | +1.64% | +3.22 s | 12,686→12,686 | +0.030 | +0.0043 | **+0.0312** | fail：LPIPS + 资源 |
| 24 | 42 | 207.8→212.5 s | +2.26% | +4.09 s | 13,338→13,338 | +0.613 | +0.0005 | −0.0258 | fail：资源 |
| 24 | 43 | 211.3→211.3 s | +0.02% | +3.30 s | 16,074→13,338 | −0.047 | +0.0179 | **+0.0127** | fail：LPIPS |
| 24 | 44 | 208.2→211.2 s | +1.45% | +3.29 s | 13,338→13,338 | +1.784 | +0.0107 | −0.0796 | fail：资源 |

- 资源条件在 pilot（−38 MiB）、12 帧 s42（−8 MiB）与 24 帧 s43（−2,736 MiB，base 采样相位偏高）通过；其余 4 个配对 wall 更慢且峰值不变或更高。
- pilot 的通过依赖 −38 MiB（0.25%）峰值差与单次 LPIPS 波动，符合“噪声内通过”的判断；三 seed 复核未复现。

### 4.2 A100（delivery_area，7000 步）

| 视图 / 分辨率 | seed | wall base→opt | Δwall | Δ训练阶段 | 采样峰值 base→opt MiB | ΔPSNR | ΔSSIM | ΔLPIPS | 门禁 |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 80 / 1600 | 42 | 171.3→172.9 s | +0.93% | +1.79 s | 28,018→28,018 | +0.278 | −0.0009 | +0.0009 | fail：资源 |
| 80 / 1600 | 43 | 171.9→173.5 s | +0.89% | +2.38 s | 28,588→28,018 | **−0.272** | −0.0089 | **+0.0297** | fail：PSNR + LPIPS |
| 80 / 1600 | 44 | 171.1→173.2 s | +1.20% | +1.83 s | 19,422→19,422 | +0.191 | −0.0005 | +0.0047 | fail：资源 |
| 160 / 1600 | 42 | 209.0→212.4 s | +1.65% | +2.76 s | 25,290→25,290 | +1.243 | +0.0245 | −0.0679 | fail：资源 |
| 160 / 1600 | 43 | 211.9→213.6 s | +0.77% | +1.31 s | 32,698→32,698 | +0.702 | +0.0175 | −0.0413 | fail：资源 |
| 160 / 1600 | 44 | 209.4→214.2 s | +2.29% | +2.55 s | 25,290→32,698 | **−1.051** | **−0.0223** | **+0.0577** | fail：三项质量 + 资源 |
| 80 / 2000 | 42 | 179.3→182.2 s | +1.59% | +2.56 s | 32,638→19,422 | **−0.376** | **−0.0106** | **+0.0249** | fail：三项质量 |
| 80 / 2000 | 43 | 180.0→182.5 s | +1.38% | +2.53 s | 19,422→19,422 | +0.019 | −0.0008 | −0.0074 | fail：资源 |
| 80 / 2000 | 44 | 178.9→182.2 s | +1.87% | +3.49 s | 19,422→19,422 | −0.190 | +0.0016 | **+0.0196** | fail：LPIPS + 资源 |

- 2000 px s42 的峰值 32,638→19,422 MiB 是 base 臂的采样相位偏高（其余五轮均为 19,422），不是打包收益；该配对因质量失败。
- 160 视图 s42/s43 质量明显改善但资源失败；s44 质量与资源同时失败。160 视图的基线跨 seed 波动约 1.6 dB，单个 seed 的 ±1 dB 差值不能外推。

### 4.3 汇总统计（16 个配对）

| 指标 | 结果 |
|---|---|
| 门禁通过 | 1 / 16（仅 pilot，噪声内） |
| wall 更慢 | 16 / 16，中位 +1.29%，最大 +2.29% |
| 训练阶段更慢 | 16 / 16，中位 +2.56 s（约为训练阶段耗时的 1.4%），最大 +4.09 s |
| 质量超出容差 | 7 / 16（PSNR 3、SSIM 2、LPIPS 7；有重叠） |
| 资源未改善 | 11 / 16 |
| 采样峰值 | 5 个下降（−8 至 −13,216 MiB）、2 个上升（+78、+7,408 MiB）、9 个相同；均为 geometry 阶段采样相位，训练阶段峰值无稳定方向 |

## 5. 解释与失败模式

- **变慢发生在训练阶段**：16 个配对的训练阶段一律更慢，而几何、预处理、导出阶段无系统差异。平均约 +2.5 s / 约 1.4% 的幅度与“打包布局的额外重排、索引与访存开销”一致；候选同时把 worker 降到 4，二者的贡献没有单独消融（见 §8）。
- **峰值无收益的结构性原因**：trial 采样峰值由 VGGT 几何阶段决定（每个配对都如此），训练阶段自身只有 1.2–2.3 GB。打包即使降低训练器显存，也不会改变 trial 峰值；个别配对的 ±GB 级峰值差是 0.5 s 采样相位，不是打包效果。
- **质量失败不是“打包劣化”**：差值符号随机（PSNR −1.05 至 +1.78 dB，LPIPS −0.080 至 +0.080），失败项集中在 LPIPS 且幅度接近或略超 0.01 容差；160 视图基线跨 seed 已达 1.6 dB。结论只能是“无法证明非劣”，不能写成质量下降。
- **为什么 pilot 通过**：峰值 −38 MiB（0.25%）、wall +0.9%、单次 LPIPS −0.028；三 seed 复核后资源与质量失败各 3 次，说明单次通过不可复用。
- **为什么提高分辨率/帧数没有改变结论**：2000 px 与 24 帧仍是 wall +1.4–2.3%、训练阶段 +2.5–4.1 s，没有出现“训练占比变大后打包转正”的拐点；峰值仍由几何阶段决定。

## 6. 复现

批次目录内的 `batch.env`、`run_job.sh`、`specs/`、`plans/`、`fixtures.json` 与 `archive/environment-lock.json` 保留了当次参数；本机快照见 [证据目录](../artifacts/experiments/dual-gpu-2026-11/README.md)。主要入口：

```bash
# 1) 连续窗口 fixture（training_overrides 控制 views / 分辨率 / max_frames）
python scripts/build_contiguous_fixtures.py --config CONFIG.json --work-root "$WORK"

# 2) 每个 spec 预检；两臂 selection 必须逐字节一致
python scripts/route_experiments_v3.py "$WORK/specs/training-opt/<spec>.json" --preflight

# 3) 逐条运行 base/opt 波次（flock + 统一 deadline）
python scripts/supervise_route_experiments.py "$WORK/plans/training-opt/wave-01.json" \
  --locked --deadline-epoch "$DEADLINE"

# 4) 非劣性 + 资源门禁
python scripts/summarize_vggt_training_opt.py \
  --baseline "$WORK/runs/<base>" --candidate "$WORK/runs/<opt>" \
  --work-root "$WORK" --out "$WORK/training-opt-gate-s42.json"
```

| 轮次 | 视图 | `max_frames` | `preprocess_max_side` | `training_overrides` |
|---|---:|---:|---:|---|
| §10 4090 | 12 | 12 | 1600 | `{"gsplat_packed": true, "gsplat_train_workers": 4}` |
| §10 A100 | 80 | 80 | 1600 | 同上 |
| §12 A100 | 160 | 160 | 1600 | 同上 |
| §13 A100 | 80 | 80 | 2000 | 同上 |
| §13 4090 | 24 | 24 | 1600 | 同上 |

- 每对约 2 × 7000 步；4090 12/24 帧约 214–220 s/轮，A100 80 帧约 171–173 s/轮，160 帧约 209–214 s/轮，2000 px 约 179–182 s/轮（均为整 trial wall）。
- 本报告只复核训练优化；MV、官方 F1、路线比选与 confirm 未在本轮运行，不参与结论。

## 7. 决定与影响

- `gsplat_packed=False`、`gsplat_train_workers=None` 保持默认；`PROFILES[FAST]` 与 `fast-vggt-v1` 未修改。
- `degraded()` 的 OOM 回退仍会打开 `gsplat_packed`（本次没有修改回退行为）；本报告只否定“把打包 + 4 workers 提前作为默认”。
- 没有生产部署、`VERSION`、API/Worker/OSS、客户端或生产 5090 变更；证据与文档是本轮唯一的交付面。

## 8. 重新评估的触发条件

- gsplat 升级或换用不同的打包实现（当前锁定 `512d366b67073d77ca099ede742683c165dfc23b`），且改动涉及光栅化/数据布局。
- 出现新的、能消除每步重排开销的打包路径，或打包 + 默认 worker 的独立消融结果（本报告只测了打包 + 4 workers）。
- 训练阶段成为显存瓶颈（当前峰值由几何阶段决定；例如高斯数或分辨率大幅提高后训练峰值接近显存上限）。
- GPU 架构、驱动或 torch 大版本变化（本轮两台均为 torch 2.12.0+cu130、驱动 580）。
- 任何重新评估都要求同一门禁、至少 3 个 seed × 2 台设备、同 fixture 同几何；单 seed 或单设备结果不足以晋级。

## 9. 证据与边界

- 本机快照：[`artifacts/experiments/dual-gpu-2026-11/`](../artifacts/experiments/dual-gpu-2026-11/README.md)，含两机批次的 gate、fixtures、specs/plans/resources、run JSON（`metrics`/`trial_validation`/`config`/`stages`）、日志、环境锁与 `MANIFEST.sha256`；4090 于 2026-11-29 关机退役，快照是该机 JSON/日志证据的留存副本。
- 4090 输入与运行时数据：四个批次的 `inputs/`（96 张、52.9 MiB）、`data/`（59.6 MiB）、`upstream/`（10.9 MiB）与 `system-libs/` 保存在本机 `.cache/4090-retired/`（gitignored）。
- 未迁移：`MVDp_s2.pth`（7.9 GB 公开权重）、虚拟环境、下载缓存、`git archive` 与 PLY/SPZ/NPZ/JPG 产物；原因见证据目录 README。
- 限制：每台设备只覆盖一个训练场景；峰值为 0.5 s 采样，相位差可能达到数 GB；没有 MV 几何、官方 F1 或生产链路数据。以上均不进入本报告的结论。

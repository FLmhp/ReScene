# 双 GPU 研究证据快照（2026-11-29）

本目录是 2026-11-29 双 GPU FAST 路线与 VGGT 训练优化研究在本机的规范证据副本。A100 远端目录仍在线；
4090（`rescene-4090`）于 2026-11-29 完成归档、按计划退役；本快照是其批次 JSON、日志与锁文件的留存副本。原始路径与批次名一一对应，
文件内容未改写；`MANIFEST.sha256` 记录每个文件的大小无关哈希（SHA-256）。

## 内容

| 路径 | 来源 | 文件数 | 内容 |
|---|---|---:|---|
| `4090/dual-route-20261129T044651Z-59741a279fe0/` | `/root/autodl-tmp/` | 141 | 第一轮 screen 的 gate、fixtures、specs、plans、resources、runs JSON、logs |
| `4090/dual-route-20261129T062034Z-af7fe330d260/` | 同上 | 145 | 第二轮（含 §9.3 训练优化 pilot） |
| `4090/dual-route-20261129T072946Z-87203453cfc3/` | 同上 | 396 | 第三轮：route screen、MV、6 个训练优化 run |
| `4090/dual-route-20261129T101020Z-9c16213b0184/` | 同上 | 164 | 第四轮：24 帧训练优化 6 个 run |
| `4090/rescene-mv4090/runs/**/*.json` | `/root/autodl-tmp/rescene-mv4090/runs` | 208 | 4090 历史 MV/VGGT 运行的 phase/stage 元数据 |
| `4090/rescene-mv4090/queue/**/*.json` | `/root/autodl-tmp/rescene-mv4090/queue` | 39 | 队列 job/attempt/failure 元数据与 `queue.log` |
| `a100/dual-route-*/` | `/home/loch/rescene-data/` | 828 | 五个 A100 批次同口径证据（含 160 视图与 2000 px 轮） |
| `MANIFEST.sha256` | — | 1922 | 全部证据文件（含本 README）的 SHA-256 |

- 仅迁移文本证据（`.json`、`.log`、`.err`、批次脚本、`batch.env`）与 `archive/environment-lock.json`；不含二进制产物。
- `runs/` 只保留 JSON（`config`、`benchmark`、`metrics`、`trial_validation`、`stages/*`、`photometric_*`、`environment`）。

## 未迁移项与原因

| 项 | 大小 | 原因 |
|---|---:|---|
| `MVDp_s2.pth` | 7.9 GB | 公开权重（`Zhenggang/MV-DUSt3R` 的 `checkpoints/MVDp_s2.pth`，7,938,711,245 字节）；4090 上行约 160 KB/s，传输需约 14 小时。来源与用途见 [A100 大数据集训练报告](../../../docs/A100_LARGE_DATASET_TRAINING_REPORT.md) §5 |
| `.venv`、`env/` | 7.5 GB | 可由锁文件与安装记录重建，不属于部署输入 |
| `incoming/`、批次 `archive/`、`root/` | 3.1 GB / 2.3–2.9 GB / 11 MB | 下载缓存、环境镜像与 `git archive`；源码由提交与锁重建 |
| `runs/`、`mv/` 的 PLY/SPZ/NPZ/JPG | 数 GB | 渲染与重建产物，可由 run 配置、输入与 seed 重建 |

- 输入与运行时数据：四个批次的 `inputs/`（96 张、52.9 MiB）、`data/`（59.6 MiB 原始场景）、`upstream/`（10.9 MiB MV 源码）与 `system-libs/`（0.3 MiB）已解包在本机 `.cache/4090-retired/`（gitignored）。
- 4090 的 `queue/inputs`、`queue/attempts/*/logs` 未迁移；队列 JSON 与 `queue.log` 已归档。`runs` 的 PLY/SPZ/NPZ/JPG、`.venv` 与 `env/` 未复制，可由配置、提交和锁重建。

## 校验

```bash
cd artifacts/experiments/dual-gpu-2026-11
sha256sum -c MANIFEST.sha256
```

Windows 无 `sha256sum` 时可用 `Get-FileHash` 逐项核对，或只抽查关键 gate：

```bash
jq -r '.passed, .failures[]' 4090/dual-route-20261129T101020Z-9c16213b0184/training-opt-gate-s42.json
```

## 关联文档

- 训练优化复核：[VGGT_TRAINING_OPTIMIZATION_REPORT.md](../../../docs/VGGT_TRAINING_OPTIMIZATION_REPORT.md)
- 研究总账：[DUAL_GPU_ROUTE_STUDY.md](../../../docs/DUAL_GPU_ROUTE_STUDY.md) §9–§13
- 大数据集训练：[A100_LARGE_DATASET_TRAINING_REPORT.md](../../../docs/A100_LARGE_DATASET_TRAINING_REPORT.md)

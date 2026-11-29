# 双 GPU FAST 几何路线研究与生产切换

规划基准 `2ad3125`，分支 `codex/dual-gpu-fast-colmap`。本轮已完成两机 screen 实测（§6：批次源码固定为
`59741a2`，共 8 个 100 步试次），但 **screen 门禁未通过：没有 7000 步、没有官方 F1、没有 confirm，也没有生产
激活或真实 checkpoint 恢复**。生产 FAST 仍为 `fast-vggt-v1`；生产侧只做过只读检查，未变更配置/服务/数据，
未提交任务。适配器 SPZ 缺陷已在独立提交 `b9e529f` 修复并验证，但不回写本批证据。§5 历史账本与本轮 screen 严格分开。
第二轮（连续窗口重设计 + VGGT 训练优化对照，批次 `dual-route-20261129T062034Z-af7fe330d260`）见 §9：两机
screen 仍未通过，无 7000/官方 F1/confirm，COLMAP 线停止；生产默认未变。

训练优化的专项复核（16 个配对、资源与质量口径、复现命令与不采纳决定）见
[VGGT 训练优化复核报告](VGGT_TRAINING_OPTIMIZATION_REPORT.md)。§9–§13 的原始证据已在本机归档：
[artifacts/experiments/dual-gpu-2026-11](../artifacts/experiments/dual-gpu-2026-11/README.md)；4090 于 2026-11-29 退役，A100 批次仍在线。

## 0. 证据分级

| 标签 | 含义 |
|---|---|
| 本轮 screen 实测 | 2026-11-29 批次 `dual-route-20261129T044651Z-59741a279fe0` 的真实 GPU 100 步试次（§6）；只证明覆盖/资源/失败，不是质量或晋级证据 |
| 历史实测 | 上一轮已落地产物（§5），本轮未重跑，也不与本轮 screen 合并 |
| 分支代码 | 已写入工作树并在 screen 批次中按冻结源码执行，但未投产，不代表可用 |
| 连接观测 | SSH/网络层，仅证明可达性 |
| 初步只读 | 现有资产的 CPU 对照；非新批次 pin、非 GPU 结果 |
| 未运行 / blocked | 无产物；不得写成通过或用旧数据补数 |

## 1. 候选与不可变边界

- 候选 `fast-colmap-sparse-v1`：FAST + `geometry_backend="colmap"`、`use_bundle_adjustment=True`；其余继承 FAST
  （80 帧、1600 px、7000 步、sparse 初始化、`SIMPLE_RADIAL`、独立内参、incremental mapper、dense/MVS/meshing 关闭）。
- 对照 `fast-vggt-v1` 为现行默认；`balanced-vggt-reference-v1` 只在原 FAST 真实算法失败时作同机非劣性参考。
- 入口（分支代码；screen 批次已按冻结源码执行，未投产）：`config.py::fast_geometry_config(backend)`；实验规格顶层 `fast_geometry_backend`
  仅供 FAST 试次，旧规格哈希不变；`PROFILES` 与通用 `with_overrides` 不动。
- 选 COLMAP 因其已在生产引擎路径，不引入新权重/环境；它尚未获胜，只有 §4 门禁能触发切换。

## 2. 路由与恢复约束（分支代码；仅 screen 试次，未投产）

- 路由只读 Worker 环境 `RESCENE_FAST_GEOMETRY_ROLLOUT`：未设置/`vggt` → 旧路线；`colmap` → 全部 FAST；
  `canary:<uuid>[,…]` → 精确 job ID；非法/空值 `ValueError`，Worker 在领取租约前退出。API、用户输入、job JSON 不能决定路由。
- 恢复时先读 checkpoint `config.json`：必须 `name="fast"`、`geometry_backend∈{vggt,colmap}`、`dense_reconstruction=false`；
  不符则拒绝复用，不覆盖归档、不拼接产物。已恢复路线优先于当前开关。
- COLMAP 空点失败，不得进入 VGGT 的 empty-sparse 回退；生产降级不自动切回 VGGT，由切换事务回滚 Worker。
- `benchmark.json`/`metrics.json` 在有键时记录 `geometry_route`，旧输出不新增空值。
- 本轮 **未执行任何 checkpoint 恢复或候选 checkpoint 中断恢复**；§6 的 screen 失败不验证恢复、fencing 或生产路由。

## 3. 同机配对实验

两台独立主机、独立试次，不做跨机 DDP，不合并速度/显存。批次名 `dual-route-<UTC>-<commit12>`，同一完整提交的
`git archive`、各机独立目录与原 runtime；同机必须同环境锁，环境变化整对重采。统一绝对截止 `start+30h`；
批次 ≥20 GiB 空闲、单 trial 预算 5 GiB；复用各机原有唯一研究锁。

| 设备 | 场景（视图/冻结验证） | screen | confirm |
|---|---|---|---|
| A100 | delivery_area、playground（80/8） | seed 42，100→7000 | seed 43/44；terrains、forest seed 42 |
| 4090 | golden-kitchen（12/3）、playground（12/2） | seed 42，100→7000 | seed 43/44 |

- 每波只输出一个 `plans/<stage>/wave-NN.json`，不覆盖；100 步只查覆盖/空点/OOM/导出，不按 PSNR 选路线；失败不重试。
- 原 FAST 仅在真实算法失败（非 OOM/时限/外部 PID/归档或依赖错误）且候选 100 合格时，才补同机 BALANCED 100/7000。
- 4090 不上 80 视图、不按 OOM 降为 8；A100 的 terrains/forest 留出集在确认阶段不得调参。
- 执行状态见 §6：本轮两机只完成 screen 的 100 步 wave-01；候选 100 未过完整性，`plan` 返回
  `no eligible trials`，故上表的 7000 步、BALANCED 参考与 confirm 均未发生。

## 4. 评测与门禁

- 验证图可参与几何位姿，但不得进入 gsplat 优化；报告写 photometric holdout。`allow_missing_validation=false`；
  每个验证图必须同时有渲染和真实 sparse 支持，少一张即该格不成立。
- A100 官方评测复用 `scripts/evaluate_large_study.py`（`--frozen-root` 指向 `ready`，`--scene` 显式），2 cm F1；
  必须 `available=true`、`point_metric_method="eth3d_official"`、threshold=0.02、评测器/MLP/参考模型身份一致，
  `evaluation_registered_images` 等于全部已注册相机。4090 只做 photometric/覆盖，不借 80 图真值。
- 自提交 `4c49f6b` 起，Sim(3) 对齐旋转由相机朝向（SO(3) 均值）求解，中心只提供尺度与平移；
  `pose_rotation_error`/`pose_ate` 与更早的表不可直接比较（旧旋转误差是中心拟合产物）。
- 7000 步候选完整性：`trial_validation.valid=true`、无 degradation/OOM、step 6999、split=val、验证 8/8 或 3/3、2/2
  的 sparse+render、PLY/SPZ 点一致、注册率 ≥0.95、total/wall 正有限、`max(采样峰值,训练器峰值)` ≤37/22 GiB
  （A100/4090）、无外部 compute 且采样有效。
- 对同机健康参考：PSNR ≥ref−0.20 dB、SSIM ≥ref−0.01、LPIPS ≤ref+0.01、注册率 ≥ref−0.02、total/wall ≤1.15×；
  所有量有限，不按设备/场景均值冲抵。
- A100 官方：F1 ≥max(0.005, ref−0.005)、旋转误差 ≤min(10°, ref+2°)、ATE/参考相机包围盒对角线 ≤min(0.10, ref+0.01)。
- 每机每阶段写 `route-gate-<stage>.json`，只有全部必需条目通过才返回 0；`confirm` 还要求同批 `screen` 已通过。
  两机四个 screen 格合并后至少一格“原 FAST 真实失败、候选通过”，否则不扩大生产暴露。门限不得事后修改。

## 5. 历史实测账本（A100 `a100-large-v1` 与 4090 配对；本轮未重跑）

基准路径 `ssh://locx.top//home/loch/rescene-data/a100-large-v1/`。权威汇总为 `summary-baseline.json`/`.md`、
`summary-candidate.json`/`.md`。`valid` 列严格取原始 summary 标签：
`yes`=JSON true、`no`=false、`—`=null。原始口径：baseline 7 yes / 2 no / 5 —；candidate 1 yes / 0 no / 5 —。
证据码：S=spec JSON、V=trial_validation.json、F=trial_failure.json、D=degradation.json、
O=evaluation/official.json、F1s=evaluation/official-f1-gsplat.json、R=resources JSON。指标取 summary，
`samp`/`wall` 取 resources，`peak` 为记录值。历史 §8 只存在于原工作树的未提交报告；基准分支的
`A100_LARGE_DATASET_TRAINING_REPORT.md` 没有该节，本分支不回写。两机未做同代码/同环境锁校准。

### 5.1 A100 14 条基线（seed 42）

| # | slot（scene/profile/size） | summary valid | failure / absence | metrics（PSNR/SSIM/LPIPS；reg/val-reg；total/mapping s；peak MiB） | official / F1 | evidence | resource（samp/peak/wall，valid） |
|---|---|---|---|---|---|---|---|
| 1 | delivery_area-fast-baseline-80 | **no** | F `degraded`；V `valid=false`，D `{empty_sparse, vggt→BA}`；指标来自降级 BA 腿 | 22.061/0.868/0.259；1.000/1.000；280.5/—；36,538 | O pose_only，F1=null | S,V,F,D,O,R | 537/36,538/281.1（false） |
| 2 | delivery_area-balanced-baseline-80 | **yes** | 无；V step 19999，8/8 render+support | 22.119/0.831/0.271；1.000/1.000；496.1/—；28,018 | O pose_only，F1=null；ATE 0.291，rot 2.08°，images 80 | S,V,O,R | 959/28,018/497.5（true） |
| 3 | delivery_area-quality-baseline-160 | **yes** | 无；低 PSNR 追到稀疏/dense 点不足（历史 §8） | 17.929/0.760/0.529；0.994/1.000；2087.5/325.2；1,518 | O `eth3d_official`，threshold 0.02，F1=0.000，images 159，ATE 2.043，rot 146.57° | S,V,O,R | 4,029/1,518/2088.7（true） |
| 4 | delivery_area-quality-baseline-250 | **yes** | 无；250/250 注册与 F1=0 并存 | 21.937/0.853/0.316；1.000/1.000；3347.5/707.2；1,656 | O `eth3d_official`，F1=0.000，images 250，ATE 1.933，rot 149.73° | S,V,O,R | 6,454/1,656/3349.1（true） |
| 5 | playground-fast-baseline-80 | **—** | F `algorithm`；training.log `ValueError: Selected validation sources are missing from registered images`；D `{empty_sparse+ba_failed+colmap_sparse}`；无 V | 全部 photometric —；mapping 212.3；peak 36,456 | 无 evaluation/ | S,F,D,R；无 V/O | 599/36,456/314.0（false） |
| 6 | playground-balanced-baseline-80 | **—** | F `algorithm`，同 ValueError；D `{ba_failed+colmap_sparse}`；无 V | 全部 photometric —；mapping 162.3；peak 36,456 | 无 evaluation/ | S,F,D,R；无 V/O | 532/36,456/279.0（false） |
| 7 | playground-quality-baseline-160 | **yes** | 无（val-reg<1）；V `valid=true` 但 8 个验证源仅 7 个有 render+support | 17.812/0.696/0.278；0.900/0.875；2522.7/665.8；8,332 | O `eth3d_official`，F1=5.47419e-05，images 144，ATE 0.415，rot 87.50° | S,V,O,R | 4,867/8,332/2525.1（true） |
| 8 | playground-quality-baseline-250 | **yes** | 无（val-reg<1）；同样 7/8 支持缺口 | 15.890/0.641/0.475；0.980/0.875；4241.9/1550.5；5,884 | O `eth3d_official`，F1=0.0164776，images 245，ATE 0.576，rot 40.48° | S,V,O,R | 8,170/5,884/4244.1（true） |
| 9 | terrains-fast-baseline-80 | **—** | F `frozen_views_missing`；`missing_rendered=[]`、7 个 `missing_sparse_support`、`required_views=7`；无 V | 20.967/0.760/0.380；1.000/**0.125**；184.6/—；19,422 | 无 evaluation/ | S,F,R；无 V/O | 339/19,422/186.1（false） |
| 10 | terrains-balanced-baseline-80 | **yes** | 无 | 23.449/0.857/0.235；1.000/1.000；520.7/—；28,018 | O pose_only，F1=null；F1s `eth3d_official` F1=0.0086473，images 80，ATE 0.1009，rot 20.14° | S,V,O,F1s,R | 986/28,018/523.6（true） |
| 11 | terrains-quality-baseline-250 | **yes** | 无 | 21.148/0.880/0.268；1.000/1.000；3249.4/384.8；2,530 | O `eth3d_official`，F1=0.000430562，images 250，ATE 0.0922，rot 9.23° | S,V,O,R | 6,264/2,530/3251.3（true） |
| 12 | forest-fast-baseline-80 | **—** | F `algorithm`，同 ValueError；D `{empty_sparse+ba_failed+colmap_sparse}`；无 V | 全部 photometric —；mapping 195.5；peak 34,652 | 无 evaluation/ | S,F,D,R；无 V/O | 576/34,652/301.1（false） |
| 13 | forest-balanced-baseline-80 | **no** | F `degraded`；V `valid=false`，D `{ba_failed+colmap_sparse}`；指标来自降级 COLMAP 腿 | 18.768/0.588/0.362；0.975/1.000；809.2/214.5；34,652 | O pose_only，F1=null | S,V,F,D,O,R | 1,555/34,652/809.6（false） |
| 14 | forest-quality-baseline-250 | **—** | F `algorithm`；stages/geometry.json `BackendError: command failed (1)`，backend=colmap，2439.9 s，failed；无 V | 全部 photometric —；mapping —；peak 1,154 | 无 evaluation/ | S,F,R；无 V/O | 4,695/1,154/2444.6（false） |

每行另有冻结 spec `specs/a100-large-v1-baselines/<slot>.json`、`resources/<slot>.json`，以及
`runs/<slot>/{trial_validation.json,trial_failure.json,degradation.json}`（存在者）与
`runs/<slot>/evaluation/{official.json,official-f1-gsplat.json}`（存在者）。

### 5.2 A100 6 条候选（seed 42）

| # | slot | summary valid | failure / absence | metrics（PSNR/SSIM/LPIPS；reg/val-reg；total/mapping s；peak MiB） | official / F1 | evidence | resource（samp/peak/wall，valid） |
|---|---|---|---|---|---|---|---|
| 15 | delivery_area-fast-depth15-80（`vggt_depth_confidence=1.5`） | **—** | F `frozen_views_missing`；7 个 required 中 4 个缺 sparse 文件；无 V | 19.532/0.768/0.404；1.000/**0.500**；171.5/—；28,018 | 无 evaluation/ | S,F,R；无 V/O | 332/28,018/172.4（false） |
| 16 | playground-fast-depth15-80 | **—** | F `algorithm`，同 ValueError；D `{empty_sparse+ba_failed+colmap_sparse}`；无 V | 全部 photometric —；mapping 204.0；peak 36,456 | 无 evaluation/ | S,F,D,R；无 V/O | 584/36,456/306.8（false） |
| 17 | delivery_area-balanced-track64k-80（`vggt_track_observation_limit=65536`） | **yes** | 无；V step 19999，8/8 render+support | 21.684/0.828/0.280；1.000/1.000；493.6/—；28,018 | O pose_only，F1=null | S,V,O,R | 953/28,018/494.5（true）；唯一有可用配对的候选 |
| 18 | playground-balanced-track64k-80 | **—** | F `algorithm`，同 ValueError；D `{ba_failed+colmap_sparse}`；无 V | 全部 photometric —；mapping 276.7；peak 28,018 | 无 evaluation/ | S,F,D,R；无 V/O | 775/28,018/403.3（false） |
| 19 | delivery_area-quality-global-250（`colmap_mapper=global`） | **—** | F `frozen_views_missing`；7 个 required 中 2 个缺 sparse 文件；无 V | 22.559/0.877/0.245；1.000/**0.750**；2287.3/98.6；2,098 | 无 evaluation/ | S,F,R；无 V/O | 4,420/2,098/2288.3（false） |
| 20 | playground-quality-global-250 | **—** | F `frozen_views_missing`；7 个 required 中 5 个缺 sparse 文件；无 V | 12.844/0.544/0.800；1.000/**0.375**；954.1/169.7；950 | 无 evaluation/ | S,F,R；无 V/O | 1,842/950/955.2（false） |

候选 spec 在 `specs/a100-large-v1-candidates/<slot>.json`；`resources` 与 official/evaluation 路径同 §5.1。

### 5.3 候选门禁与晋级（`summary-candidate.json`，未改写）

| candidate | 场景 / baseline | passed | failures | 定量说明 |
|---|---|---|---|---|
| fast-depth15 | delivery_area / #1 | false | `candidate_unusable` | 候选 #15 summary `—` |
| fast-depth15 | playground / #5 | false | `candidate_unusable` | 候选 #16 summary `—` |
| balanced-track64k | delivery_area / #2 | false | `psnr`, `total_seconds` | ΔPSNR −0.4345 dB，耗时比 0.9949；note `point_fscore unavailable; promotion relies on photometric, registration and timing gates` |
| balanced-track64k | playground / #6 | false | `candidate_unusable` | 候选 #18 summary `—` |
| quality-global | delivery_area / #4 | false | `candidate_unusable` | 候选 #19 summary `—` |
| quality-global | playground / #8 | false | `candidate_unusable` | 候选 #20 summary `—` |

`promotion` 三条均 false；本批无 seed 43/44、无留出确认。

### 5.4 口径分层与缺口（不得合并）

1. **四层判定不同**：原始 summary valid 不等于 `trial_validation.valid`、`resources.valid/returncode` 或 gate 通过。
   #5/#6/#9/#12/#14 summary `—` 但 `resources.valid=false` 且有 `trial_failure`；#1/#13 summary `no` 且 V `valid=false`；
   #7/#8/#17 summary/gate 为 yes 或 V valid，仍有 7/8 支持或 gate 失败。
2. **指标不等于成功**：#9/#15/#19/#20 有 PSNR/SSIM/LPIPS 但 summary `—` 且无 V；#1/#13 的指标来自降级腿。
   缺失指标（`—`）只表示无证据，永不表示成功。
3. **历史报告 §8（原工作树未提交版本）用另一套措辞**：如 terrains FAST 在该节写 `false`，原始 summary 为 `—`；
   本账本以 `summary-*.json/md` 为准。
4. **官方证据不均**：`eth3d_official` 仅 #3/#4/#7/#8/#11 的 O 与 #10 的 F1s 侧车；#1/#2/#13/#17 为 pose_only、F1=null；
   #6 无 O；所有候选失败均无 evaluation/ 目录；没有任何候选 gate 使用 point_fscore，gate note 已明示。
5. **验证身份缺口**：历史 spec 均 `allow_missing_validation=true`、`keep_artifacts=false`、每尺寸 8 个验证源、仅 seed 42；
   `trial_validation.json` 记 `pose_and_gt_geometry="not measured for this scene"`；历史批次本身无 reference→reference、
   已知 Sim(3) 正对照或冻结源 origin 检查；本轮初步只读对照见 §5.6，不能补作历史证据。
6. **不可读原因**：`runs/forest-quality-baseline-250/logs/geometry.log` 超过只读 SSH 1 MiB 文本上限，只能读
   `stages/geometry.json`；精确 COLMAP 错误文本是已记录缺口，不是推断。
7. **环境身份**：summary 固定 `environment-lock.json` SHA-256
   `2483977c8ac872acff2928bf2ab7e9d7b87caa78207789b810a3c2d0e9582d73`（`/home/loch/rescene-archive/a100-large-v1/environment-lock.json`）；
   逐 run spec 带同一锁与 SHA，`resources` 带逐 spec `spec_sha256`。
8. 本账本未改任何文件、未跑训练/评测、未用 GPU；远端 grep/glob 超时，证据来自限定路径的逐文件读取。

### 5.5 4090 配对（独立设备，不与 A100 合并）

golden-kitchen 12 视图、7000 步、seed 42；MV 为 `filtered_mv_geometry`（4 px 规则，`raw_p90_within_4px=false`）：

| 臂 | 注册/验证 | PSNR | SSIM | LPIPS | total (s) |
|---|---|---:|---:|---:|---:|
| VGGT 7000 | 12/12 / 3/3 | 12.7242 | 0.32035 | 0.67537 | 204.304 |
| MV 7000 | 12/12 / 3/3 | 13.9973 | 0.26575 | 0.59008 | 251.701 |

- MV 相对 VGGT：PSNR +1.273 dB、SSIM −0.0546、LPIPS −0.0853、总耗时约 +23%；仅一场景且经过滤，不能作默认替换依据。
- playground：默认 12 视图 VGGT `empty_sparse`+BA 回退 invalid；depth=1.5 仍 invalid；8 视图仅 162 gauss invalid；
  depth=1.0 仅运行完整性、非质量证明；MV 100 的 view 6 在 4 px 后保留 0 点，attempt failed。
- 4090 证据路径 `D/runs`、`D/queue/attempts`、`D/logs`；未与 A100 做同代码/同环境锁校准。

### 5.6 既有资产只读对照（2026-11-29，非新批次 pin、非 GPU 试次）

主机 `locx.top`（`debian13`），runtime `/home/loch/rescene-stage-b979710/.venv/bin/python`
（Python 3.11.17、numpy 2.4.6、pycolmap 4.2.1）；`src/rescene/evaluation.py` SHA-256
`fad96f856cf8af989c9ece16e5ad5344897734aabe1de28beb48dffcc247c2d4`；执行源码本地 HEAD
`ac2781b9cb80756db91b2776c5f10a1b0f7ff3ea`（`c72a332` 的 style-only 后继）。仅 CPU/只读，未写远端文件、未跑训练或评测。

- 四场景 `delivery_area`/`forest`/`playground`/`terrains`：80/80 冻结源经 `source_map` 一一映射到官方 reference
  模型（无缺失、无重复），80/80 `subsets["80"]["source_sha256"]` 匹配；250 个冻结 origin 也全部一一映射。
- `reference→reference`：有限，残差在浮点容差内（ATE ~1e-15，旋转误差 ~1e-7–2e-6°）。
- 已知非平凡 Sim(3) 正对照（提交的 scale=1.7 用例及额外全轴用例）恢复 scale/rotation/translation，各场景 `passed=true`；
  共线相机中心与非有限中心负对照按预期拒绝。资产 reference camera 数 948/1028/960/660。
- 这是 2026-11-29 对现有资产的初步核对，**不是**新批次已 pin 的 source/model/frozen SHA，不替代 §4 预检或 GPU 试次，
  也不改变 §5.1–§5.5 的历史分类。

## 6. 本轮 screen 实测（2026-11-29；未确认、未部署）

本节只记录本轮真实 GPU 观测，与 §5 历史账本严格分开，也不改写 §5 的分类。批次
`dual-route-20261129T044651Z-59741a279fe0`；两机使用同一完整源码提交
`59741a279fe0252651d8cad574af6f1c37b1af43`（source tree
`46e1c092c24452935f41ec25f48117cf1460255a72dc8f961e9bab1edb196a28`，archive `e3d4a20c…04aa`）
的 `git archive`，各自独立目录与原 runtime。**只执行了 screen 的 wave-01（每机 4×100 步，共 8 臂）；
没有 7000 步、没有官方 ETH3D F1、没有 confirm、没有生产激活、没有真实 checkpoint 恢复。**
100 步只用于覆盖/空点/注册/资源和导出检查，不能按 PSNR 选路线，也不能当质量结论。

### 6.1 环境与启动

- A100 `locx.top`：根 `/home/loch/rescene-data/dual-route-20261129T044651Z-59741a279fe0`；environment-lock
  `a1df68c6…77ba`、fixtures `e744381c…1ff6`、wave-01 `957aee96…8e30`、评测器 `00655940…be44f`；
  启动空闲 93.5 GiB；复用历史 `.gpu.lock` inode 665093。主机时钟比控制端慢 32.1 s，报告本地
  `05:15:38` 折算为 **`2026-11-29T05:16:10Z` UTC**；结束后锁释放、无 compute PID。
- 4090 `rescene-4090`：根 `/root/autodl-tmp/dual-route-20261129T044651Z-59741a279fe0`；environment-lock
  `fb5aee5a…691d`、fixtures `fac413d3…`、wave-01 `546116f5…575a`；启动 `2026-11-29T05:11:35Z`、
  supervisor 结束 `05:16:19Z`（UTC；主机本地为 UTC+8，preflight 文件 `12:51` 本地 = `04:51` UTC）；
  50.6 GiB → 50.3 GiB 空闲；复用既有 `.gpu.lock` inode 9096532694。结束无残留
  supervisor/trial/colmap 进程、GPU 0 MiB、锁 probe free。
- 两机均用固定 `--deadline-epoch 1796036910`（`start+30h`），截止未重置；A100 明确未调整系统时钟。
- 预检：A100 4/4 规格重新 `--preflight`，输出与准备阶段逐字节相同；80 源、train 72 / val 8，验证 ID 与冻结集合一致，
  两臂完整 `selection` 相等。4090 4/4 `--preflight` exit 0、stderr 为空；golden 验证源 `00/08/24`、
  playground `cam04/cam05`，源 ID 与历史 `photometric_selection.json` 一致，图像映射
  `000000..000011.jpg`，两臂 `selection` 逐字节相同。两机均未按后端挑图，未使用客户数据。

### 6.2 8 个 100 步试次

| 设备 | 试次（scene / route / seed / steps） | wall (s) | 采样峰值 (MiB) | 实际结果 |
|---|---|---:|---:|---|
| A100 | delivery_area / `fast-vggt-v1` / 42 / 100 | 143.5 | 36538 | `trial_validation.valid=false`；degradation `{empty_sparse}` 后回退 COLMAP；训练/导出完成但按降级拒绝 |
| A100 | delivery_area / `fast-colmap-sparse-v1` / 42 / 100 | 85.5 | 862 | geometry stage 成功；注册 43/80；训练 proximal `ValueError: Selected validation sources are missing from registered images` |
| A100 | playground / `fast-vggt-v1` / 42 / 100 | 252.8 | 36456 | degradation `{empty_sparse, ba_failed, colmap_sparse}`；注册 40/80；训练同一 ValueError |
| A100 | playground / `fast-colmap-sparse-v1` / 42 / 100 | 96.6 | 874 | geometry stage 成功；注册 41/80；训练同一 ValueError |
| 4090 | golden-kitchen / `fast-vggt-v1` / 42 / 100 | 181.5 | 15400 | `trial_validation.valid=true`；唯一有效 100 步对照，但不是 gate 通过 |
| 4090 | golden-kitchen / `fast-colmap-sparse-v1` / 42 / 100 | 9.7 | 388 | geometry stage 成功（1.36 s），模型 5/12；训练同一 ValueError；gate 标签 `no_good_initial_image_pair` 为日志分类，见 §6.3 |
| 4090 | playground / `fast-vggt-v1` / 42 / 100 | 71.9 | 15400 | `{empty_sparse}` 降级，`trial_validation` invalid |
| 4090 | playground / `fast-colmap-sparse-v1` / 42 / 100 | 11.2 | 388 | geometry stage 成功（3.433 s），模型 4/12；训练同一 ValueError；gate 标签同上 |

- wall 取 resources/summary 的 `wall_seconds`；采样峰值为 supervisor 进程树 `nvidia-smi` 采样，不是训练器自报。
  4090 VGGT 训练器另自报 `220.5 MB` / `146.2 MB`，与采样 MiB 的单位/对象不同，未合并取大，本表只列采样值。
- A100 四臂全部 `valid=false`，supervisor exit 1，资源/阶段/plan-status 保留；36.5 GiB 接近 37 GiB 上限但
  未判 OOM，失败原因是覆盖或降级。4090 两候选 `returncode=1`、`valid=false`，无重试、无降级。
- golden VGGT 的 `valid=true` 只说明 100 步能跑通并产出指标；12 视图不适用 80 图官方真值，也不是质量/晋级证据。

### 6.3 失败分层：proximal 错误、gate 标签、部分几何成功

1. **直接失败（observed）**：4090 两候选在训练阶段由 gsplat `registered_split` 抛出
   `ValueError: Selected validation sources are missing from registered images`；`logs/training.log` 解析到
   golden 5 图/5 相机、playground 4 图/4 相机，并伴随非 PINHOLE 畸变警告。A100 两候选的 proximal 错误相同，
   注册数为 43/80 与 41/80。
2. **gate 标签不是 proximal 异常**：4090 `route-gate-screen.json` 的 `no_good_initial_image_pair` 来自
   `scripts/dual_gpu_route_study.py` 对 `logs/*.log` 尾部的日志扫描，是允许失败原因的子串匹配；同时
   `stages/geometry.json` 明确 `status=success`、backend=colmap。**不得把该标签写成 COLMAP 抛出的错误，
   也不得把 geometry `success` 写成通过。** A100 gate 的 `candidate_100:algorithm_failure` 同样是门禁分类，
   其 proximal 证据仍是训练 ValueError。
3. **可能贡献，未证明为唯一原因**：4090 golden/playground 各有 66 个 exhaustive 对，分别 16、22 对存活；
   gate 报 14、21 对达到 ≥20 verified inliers。COLMAP 使用逐图 `SIMPLE_RADIAL`（golden f≈934.80 px）、
   无 pose prior；playground 不同分辨率混合焦距、初始对 `#10/#12`、Cholesky 线性求解失败、最终 BA
   `NO_CONVERGENCE`；`colmap_runner` 的 largest-model 选择不检查冻结验证覆盖。这些是候选原因，不是已证实的
   单一根因；二进制 sparse 未解析，**具体哪些源 ID 被注册仍属推断**。
4. 已观察到、足以判失败的事实是：冻结验证图未全部进入训练注册集合，而本批 `allow_missing_validation=false`。
   因此即使把 gate 标签改成更准确的措辞，候选 100 仍不满足完整性。

### 6.4 Gate 结果与后续准入

- A100 `route-gate-screen.json`（SHA `b57efde966ce9775984a61ee368987953bed4ccd45f58dd587f73ab61f70bd17`）：
  `passed=false`；两个 cell 均为 `candidate_100:algorithm_failure` + `reference_unavailable`，无恢复案例。
- 4090 `route-gate-screen.json`（SHA `5d90ffa0b93f271922e4433bc3e14d5f62ac61dc2a9e68232dbbd7cd34ed17b7`）：
  `passed=false`，`recovery_observed=false`；failures 为两场景的 `candidate_100:algorithm_failure`、
  `reference_unavailable`，以及 `golden-kitchen-s42:fast-vggt-v1-100:splat_points_mismatch`（后者是 §6.5 的误报）。
- 两机 `--action plan` 均返回 `{"plan": null, "reason": "no eligible trials"}`（exit 2）；仅有
  `plans/screen/wave-01.json`，没有 wave-02、没有 7k、没有 BALANCED 参考、没有 confirm。
- `reference_unavailable` 表示没有可用的同机健康参考，不是通过，也不能拿另一台设备补数。没有“旧 FAST 真实失败、
  候选通过”的格；本批无恢复案例、无官方评测对象，候选不晋级，生产 FAST 保持 `fast-vggt-v1`。

### 6.5 SPZ 路径遮蔽缺陷（与覆盖失败独立）

- 批次源码 `59741a2` 的 `scripts/dual_gpu_route_study.py::_splat_failures` 先令
  `spz = run / "scene.spz"`，随后 `import spz` 把同名局部变量重绑定为模块，`load_spz` 收到模块而返回 0 点，
  于是所有试次被误报 `splat_points_mismatch`。A100 用冻结函数直接复现：同一真实产物
  `reload=False → []`，`reload=True → ['splat_points_mismatch']`；独立直接重载 PLY/SPZ 均为 25157 点。
  4090 直接重载 golden `100000/100000`、playground `2287/2287`；golden VGGT 的 trial 级失败项只有该误报
  （场景仍有 `reference_unavailable`，不是 trial 通过）；A100 顶层 gate 未列该项，但仍用同一冻结函数复现了误报。
- 修复提交为 `b9e529f18bf717e479a68f89d150c91e8cc94e7a`，**独立于批次源码 `59741a2`**：把路径变量改为
  `spz_path`，测试改为校验传入路径并解析真实最小 PLY/SPZ，另加真实点数不一致的拒绝用例；
  `tests/test_dual_gpu_route_study.py` 19 项通过，CI 绿。只修路径与测试装置，不改门限或门禁逻辑。
- 本批 fixtures/产物不可变，源码身份仍固定在 `59741a2`，未用 `b9e529f` 重跑；`route-gate-screen.json` 不变，
  **修复只消除误报，不能把本批改写成通过，也不替代真实覆盖失败证据**。本节缺陷与 §6.3 的 proximal
  训练错误是两件独立的事。

### 6.6 4090 runtime 口径 caveat

- 默认导入（试次子进程、`colmap_runner`、metrics/evaluation）= site-packages `pycolmap` 4.2.1
  （dist `pycolmap-cuda12==4.2.1`）。VGGT 控制路径在 import 前把 `.compat/pycolmap310` 置顶，为 3.10.0，
  `.so` SHA `eb59bc7f…`；只有 `vggt_command` 传 `--pycolmap-dir`。这是既有双代码路径，不是批次中途换环境。
- 本批 `environment-lock.json`（`fb5aee5a…691d`）不含包版本；四个 trial 的 `environment.json`
  同为 `e9df1d49…`，也无 pycolmap 字段；`host-preflight.json`（`d2358101…`）把 `pycolmap_compat`
  写成 `"4.2.1"`，而 `pycolmap_compat_sha256=eb59bc7f…` 指向 3.10.0 的 `.so`，字段标签混用。
  历史运行时锁 `5c382fedeb4c2751942c2bc32e91524be4701709ea7a19d6b51c38bc0bc49343` 同时记录
  `pycolmap-cuda12==4.2.1` 与 `compat_packages={"pycolmap":"3.10.0"}`；`runtime-packages.json`
  （`958b10f6…`）145/145 一致、无 `only_current`/`only_historical`。
- 结论：**pycolmap 身份不能只从本批锁钉死**，需结合历史锁与 preflight 清单；这是报告口径/锁字段缺口，
  不是已观测的环境变化。该 caveat 不把任何失败改判为通过，也不把 golden 100 步对照升级为质量证据。
- 全节不把 `geometry status=success`、SPZ 修复、pycolmap 口径澄清或 golden 100 步对照中的任何一项写成
  gate 通过或生产晋级；失败分类以 §6.2–§6.4 的原始记录为准。

### 6.7 与 §5 的边界及未运行项

- §5（`a100-large-v1` 与 4090 7000 配对）原样保留，本轮未重跑其中任何格；§6 的 8 臂不并入 §5.1–§5.5，
  §5.6 的 CPU 只读对照也不作为本批 pin。
- 未运行：7000 步、confirm 的 seed 43/44、terrains/forest 留出、BALANCED 参考、官方 ETH3D 2 cm F1、
  新批次 Sim(3)/引用映射正对照、checkpoint 恢复（含候选几何 checkpoint 中断恢复）、staging、生产 pilot
  与全局切换。VGGT 仍为生产默认。
- 生产侧只做只读检查：未变更配置/服务/数据，未提交任务，未使用生产 API/Worker/OSS/staging，未部署客户端，
  `VERSION` 未改；生产身份与现网版本未在本轮重新确认。
- 证据（均保留）：A100 `$WORK/route-gate-screen.json`、`$WORK/evidence/wave-01-causes.json`
  （`8dd8c838…78dda`）、`$WORK/evidence/direct-splat-reload-delivery_area-80-fast-vggt-v1-s42-100.json`
  （`2630b955…95b1e`）、`$WORK/evidence/gate-defect-splat-shadow.json`（`8e47228d…a1e26`）、
  `$WORK/logs/screen-wave-01-supervisor.log`、`screen-gate.log`、`screen-plan-after-wave-01.log`；
  4090 `$WORK/route-gate-screen.json`、`$WORK/resources/*.json`、
  `$WORK/runs/*/{stages,logs,metrics.json,trial_failure.json,degradation.json}`、
  `$WORK/logs/screen-wave-01.log`、`screen-wave-01-summary.json`（`8a9f4c7d…`）、`$WORK/preflight/recheck/*`。
  `WORK` 分别为 `/home/loch/rescene-data/dual-route-20261129T044651Z-59741a279fe0` 与
  `/root/autodl-tmp/dual-route-20261129T044651Z-59741a279fe0`。

### 6.8 global-mapper 探索性优化（4090，非批准候选）

- 目的：在相同冻结 12 图、相同 `SIMPLE_RADIAL`/独立内参/BA/1600 px/100 步下，只把
  `colmap_mapper` 从 `incremental` 改为 `global`，检验覆盖失败是否由 mapper 选择主导。
  这是**探索性优化**，路由名 `fast-colmap-global-v1`，不是 §1 的批准候选，不进入正式 gate，也不改任何门限。
- 规格与波次：`$WORK/specs/optimization/*-fast-colmap-global-v1-s42-100.json`（golden SHA `415861c8…c4b3`、
  playground SHA `d711a8e1…916d`），`$WORK/plans/optimization/wave-01.json`（SHA `e637aacd…6a0b`）。
  两 spec 预检输出与 incremental 候选逐字节相同（golden `cfc3d99f…`、playground `d9939c8d…`）；
  `trial_config` 仅 `colmap_mapper=global` 与路由标识不同。共 2 个 100 步试次，无重试。
- 结果（2026-11-29T05:44Z 左右，UTC；`$WORK/resources/<trial>.json`）：
  - golden：geometry `success`（1.694 s），global 重建注册 11/12（训练日志 `[Parser] 11 images, taken by 11 cameras`），
    但冻结验证 `00.png`、`08.png` 仍缺 sparse 支持；100 步训练实际执行，`trial_validation` 记
    `frozen_views_missing`（`required_views=3`），`valid=false`，wall 14.86 s，采样峰值 680 MiB。
  - playground：geometry `success`（5.8 s），global 保留 2 个 reconstruction；训练仍抛
    `ValueError: Selected validation sources are missing from registered images`，`trial_failure.reason=algorithm`，
    `valid=false`，wall 13.687 s，采样峰值 388 MiB。
- 解释：global 把 golden 的注册覆盖从 incremental 的 5/12 提升到 11/12，**但仍未覆盖全部冻结验证视图**；
  playground 仍失败。因此 mapper 选择不是唯一瓶颈，剩余失败集中在降采样后的匹配/重叠覆盖。没有 7000 步、
  没有官方 F1、没有 confirm；该探索结果不改变 §6.4 的“候选不晋级”结论，也不构成生产证据。
  当前不继续参数扫描；若要让 COLMAP 在 FAST 稀疏子集上可用，需要重新设计路线（例如更密的帧集或其他匹配器），
  那属于新的计划与评审，而不是在本批内降门限或重跑。

## 7. 生产激活前置条件（未执行）

**当前状态（2026-11-29）：未满足，未激活。** §6 两机 screen 均 `passed=false`；无 7000 步、无官方 F1、
无 confirm、无真实恢复案例；候选不晋级，生产 FAST 继续 `fast-vggt-v1`。以下 1–7 均未执行。

1. §4 两阶段门禁在 A100 与 4090 通过，且至少一格旧 FAST 真实失败、候选通过；精确提交过 `check.yml` 与审阅。
2. 只部署 Worker：不发客户端、不改 `VERSION`、API/Web/Compose、Caddy、schema 或 OSS 策略；提交与镜像/运行身份分开记录。
3. 现网核对通过（别名/GPU/权限/他人 drain）后：同 SHA 归档解包到新根，链接既有 runtime 与缓存，0600 `worker.env`，
   `PYTHONPATH` 指向新根 `src` 并验证导入来源；共享原 `RESCENE_DATA_ROOT` 与锁 inode，不持 GPU 锁启动。
4. 先在隔离的真实 PostgreSQL + 私有 OSS staging 演练：25 张公开图 + 固定视频（同 runtime ffmpeg 2 fps），
   两臂到 step 6999、28 GiB 内、split 完整；验证候选 checkpoint 中断后恢复不重做几何、仍发 `fast-colmap-sparse-v1`，
   以及受控取消为 `CANCELLED` 且无 reconstruction。`workerctl smoke` 正常不等于 ready。
5. 变更前按运维手册 §4.3 备份并实际恢复演练，记录镜像/健康读数；控制机 <2 GiB、备份不可恢复或健康异常即停。
6. pilot：drain→确认空闲→stop 旧 Worker；canary 两单公开图/视频，验 `SUCCEEDED`、OSS、metrics
   （route、`degraded=null`、step 6999、验证注册率 1.0）与浏览器 SPZ；非名单 FAST 仍为 `fast-vggt-v1`。
7. pilot 后全局 `colmap` 两单，观察 24 h 或前 20 个 FAST 终态；无新增路线失败、探针健康、队列无阻塞才记 `deployed`。

**回滚约束**：出现净失败、OOM/降级、错误路由、校验/Viewer 失败、连续两次 readiness/心跳异常或队列等待恶化即 drain，
只取消本次 test job。首选把环境改回 `vggt` 并重启新 Worker（保留双 checkpoint 识别）。**只有**确认无
`QUEUED`/`LEASED`/`RUNNING` 且带候选 resume 证据的任务、并定位为新 Worker 代码故障时，才用旧根旧代码启动：
新 Worker 不认识 `geometry_backend="colmap"` 时会覆盖候选配置或重跑几何，旧 empty-sparse 回退还可能静默切 VGGT。
候选任务 60 分钟内不能安全退出则保持 drain，记 `recovery_unconfirmed`，不强停、不重跑、不动数据库/公网镜像。

## 8. 关联文档

- [单 RTX 5090 系统部署与运维](单5090系统部署与运维.md)（备份、部署、回滚）
- [RTX 5090 大数据集训练运行手册](5090大数据集训练运行手册.md)（冻结划分、显存口径） · [开发与发布指南](../CONTRIBUTING.md)（提交、CI、源/部署身份分离）
- [双 GPU 几何路线切换计划（归档）](DUAL_GPU_ROUTE_ROLLOUT_PLAN.md)（本文件 §1–§8 的原始规划，已由 §9/§10 的实测取代）
- [连续窗口重设计计划（归档）](COLMAP_CONTIGUOUS_REDESIGN_PLAN.md)（§9 输入改造的设计稿）

## 9. 连续窗口重设计批次（2026-11-29 第二轮；两机 screen 未通过，未部署）

进度：代码 `af7fe330d2601a373bf43e1cda575c98ebee508c`（PR #10 CI run `46232968906` success），批次
`dual-route-20261129T062034Z-af7fe330d260`，两机同一 `git archive`（SHA `5913dc7f7181be51a8505b81e941a1403442a98580c7ba282e8c3107ee3928d3`），
统一绝对截止 2026-11-30T12:20:34Z（epoch `1796041234`）。本节只做研究：生产 FAST 仍为 `fast-vggt-v1`，
`VERSION`、API/Web/客户端/Worker/OSS、生产 5090 均未触碰。

### 9.1 输入改造（相对 §6 的唯一变量）

- 4090：每场景取源目录排序后的前 12 帧——golden-kitchen `00.png`–`11.png`，playground 前 5 个时间戳的
  4 相机；不再是 `_coverage_limit` 的多样性 12 图。
- A100：每场景取四相机齐全的前 20 个时间戳（80 图）；批次内 `frozen.json` 的 `subsets["80"]` 与
  `validation_source_ids` 指向连续窗口，`160`/`250` 与原 `eth3d/ready` 文件逐字节未变（测试与本机核对均覆盖）。
- 其余沿用 §1/§3：`SIMPLE_RADIAL`、独立内参、BA、sparse-only、1600 px、12/80 帧上限、100→7000 步；
  mapper 由适配器新字段 `route_overrides` 固定为 `global`（`config.json` 实测 `colmap_mapper=global`），
  未新增 route ID、未改门限、未扫描窗口。
- 身份：4090 环境锁 `fb5aee5ae6c0112ae792f5d64232c089405d51b83bb0c4b422bd20f709ba691d`（与 §6 同值，
  `src/rescene` 未改）、fixtures `754bacbb644b1b0d105491213ded703ddc825a2dc0b0c8ef94c67b0868d6873b`、
  screen wave `144f06117538ee0faaec091f79d521e83a21801c9f57aa25925ae749e2c5cd95`；A100 环境锁
  `a1df68c67c0ec4650fc2d614a180f54d062f5a5a316fd87f23ac6d2afdf577ba`、fixtures
  `e0f6d23070f773f12ddc49aad0c7e38154db941aef2b4d874c04f2b5b4d231d1`、批次 frozen
  `02064f1d…50f2`（delivery_area）与 `4aba5210…0284`（playground）、screen wave
  `ce467bcef601da7dd129023a8e76d9fc05776585f8efca64498be32ea8e38c43`。
- 预检：同场景两臂 `selection` 逐字节相同（4090 golden `d5174941…`、playground `685c2f3c…`；A100
  delivery_area `7a5e6525…`、playground `1a5ebee0…`），train/val 无交集（4090 9/3 与 10/2，A100 72/8），
  验证 ID 等于配置、`selected_sources` 全覆盖。

### 9.2 4090 screen（100 步，2 场景 × 2 路线）

| 场景 | 路线 | `trial_validation` | 注册 | 验证渲染/稀疏 | 点数 | wall | 采样峰值 |
|---|---|---|---|---|---|---|---|
| golden-kitchen | VGGT | valid | 12/12 | 3/3 | 100000 | 45.700 s | 15400 MiB |
| golden-kitchen | COLMAP(global) | valid | 12/12 | 3/3 | 433 | 17.721 s | 882 MiB |
| playground | VGGT | degraded `empty_sparse` | — | — | — | 90.056 s | 15268 MiB |
| playground | COLMAP(global) | geometry 失败 | 0 | — | — | 19.445 s | 388 MiB |

- golden COLMAP：`global` 得到 1 个 component、12 图全部重建、`Kept 1 reconstruction(s)`，验证 `00/05/11`
  都有渲染与真实稀疏支持（433 点，PLY/SPZ 一致），`trial_validation.valid=true`。
- playground COLMAP：同一 component 的 12 图在 global mapper 阶段 `Failed to create sparse model`，适配器
  记 `COLMAP did not register a reconstruction`；该场景连续窗口无可用重建。
- playground VGGT 控制臂在 geometry 降级为 `empty_sparse`，因此 playground 没有健康同机参考。
- gate `$WORK/route-gate-screen.json`（`65d2cba5d67e42ecbaffdd9f68ec18d0c74c8a72acfa060851438c2009425427`）：
  `passed=false`、`recovery_observed=false`。golden cell 失败项为 `fast_7000:not_planned`、`reference_unavailable`、
  `unplanned:fast-vggt-v1-7000`（候选 100 本身已过）；playground cell 为 `candidate_100:unclassified`、
  `reference_unavailable` 及该试次的校验缺项。按计划 COLMAP 线在此停止：没有 7000、没有官方 F1、没有 confirm，
  不重跑、不换窗口、不降门限。
- 与 §6.8 的对照（同场景同 100 步）：incremental 5/12 → global 11/12（多样性窗口）→ global 12/12（连续窗口），
  说明时间重叠是 golden 覆盖的主因；playground 仍失败，说明它另有独立瓶颈（12 图内匹配与初始化不足），
  不能用 golden 的修复外推。

### 9.3 4090 VGGT 训练优化对照（golden-kitchen 12 图，7000 步）

| 臂 | overrides | PSNR | SSIM | LPIPS | 验证注册率 | wall | 采样峰值 |
|---|---|---|---|---|---|---|---|
| base | `{}` | 15.705 | 0.342 | 0.404 | 1.0 | 218.335 s | 15400 MiB |
| opt | `gsplat_packed=true`、`gsplat_train_workers=4` | 15.956 | 0.334 | 0.376 | 1.0 | 220.268 s | 15362 MiB |

- 两臂同一连续 fixture、同一 seed 42、step 6999、split val、验证 3/3，spec SHA `88f1f51e…5356`（base）与
  `219fe701…efd1`（opt），wave `c6ebfa059d343d4cc61b7a3e266cec98d4b9f36e820ed1c034865ddd6e85c78e`。
- 门禁 `$WORK/training-opt-gate.json`（`904a2595f80ecb301fa73424109cf37aec577e76e6ac3315b0cd39adf0acda70`）
  `passed=true`：PSNR +0.25 dB、SSIM −0.0084、LPIPS −0.028、注册率相同，均在预登记非劣阈值内；资源条件由
  “峰值更低”满足（wall 更慢 1.9 s，未满足 wall 条件）。
- 按计划记为“可采用的训练优化”，但差值在采样噪声量级（峰值 −38 MiB/0.25%，wall +0.9%），**不是可测证的资源收益**，
  也不作为生产切换依据；结论限于 4090 golden、单 seed、12 图，不外推到 A100 或生产。

### 9.4 A100 screen（100 步，2 场景 × 2 路线）

| 场景 | 路线 | `trial_validation` | 注册 | 验证渲染/稀疏 | 点数 | wall | 采样峰值 |
|---|---|---|---|---|---|---|---|
| delivery_area | VGGT | valid | 80/80 | 8/8 | 100000 | 42.567 s | 19422 MiB |
| delivery_area | COLMAP(global) | geometry 失败 | 0 | — | — | 71.469 s | 862 MiB |
| playground | VGGT | degraded `empty_sparse` | — | — | — | 189.097 s | 35436 MiB |
| playground | COLMAP(global) | valid | 80/80 | 8/8 | 8690 | 102.231 s | 874 MiB |

- delivery_area COLMAP：global pipeline 找到 1 个 80 图 component、rotation averaging 成功，随后
  `Failed to create sparse model`，适配器记 `COLMAP did not register a reconstruction`（无重建）。
- playground COLMAP：`Kept 9122 tracks`、`Kept 1 reconstruction(s)`，8/8 验证有渲染与稀疏支持
  （8690 点，PLY/SPZ 一致）。
- 两机两个场景的失败方向相反（4090 挂 playground，A100 挂 delivery_area），本轮不做跨场景/跨设备补数。
- gate `$WORK/route-gate-screen.json`（`ea5ccf7c8571a6a31c95227034fd2d3c3990260c98f0a1237157774119f38bd7`）：
  `passed=false`。delivery_area cell 为 `candidate_100:unclassified` + `reference_unavailable` 及其校验缺项；
  playground cell 为 `reference_100:not_planned` + `reference_unavailable`（控制臂降级，未补 BALANCED）。
  A100 的 7000、官方 ETH3D 2 cm F1/pose/ATE、confirm 全部未运行，`evaluate_large_study.py` 无对象可评。

### 9.5 未运行项、口径与结论

- 未运行：两机 COLMAP 7000、A100 官方评测、confirm（seed 43/44）、terrains/forest 留出、BALANCED 参考、
  checkpoint 恢复（含候选中断恢复）、staging/pilot/全局切换。失败格未重跑，deadline 未改。
- 门禁标签缺口（只记录，未修正）：`COLMAP did not register a reconstruction` 不在 `ALLOWED_FAILURE_REASONS`
  白名单内，两机的该几何失败因此记为 `candidate_100:unclassified` 而非 `algorithm_failure`。它不改变任何
  pass/fail（候选 100 本就不合格），本轮不改分类逻辑，避免用事后改标签重写结果。
- 结论：连续窗口把 4090 golden 的 COLMAP 覆盖从 11/12 修到 12/12，但 playground 与 A100 delivery_area 仍无法
  建立重建；COLMAP 线未通过，候选不晋级。VGGT 训练优化门禁通过但资源差值在噪声内，生产保持 `fast-vggt-v1`。
  100 步仍只作覆盖/资源/失败证据，不作质量结论；连续窗口不是生产证据，也没有恢复案例，故不进入 confirm。
- 证据保留：4090 `$WORK/{route-gate-screen.json,training-opt-gate.json,fixtures.json,archive/environment-lock.json,plans/**,specs/training-opt/**,resources/**,runs/**,preflight/**,logs/**}`；
  A100 `$WORK/{route-gate-screen.json,fixtures.json,fixtures/eth3d-ready/*/frozen.json,archive/environment-lock.json,plans/screen/wave-01.json,preflight/**,resources/**,runs/**,logs/**}`；
  `WORK` 分别为 `/root/autodl-tmp/dual-route-20261129T062034Z-af7fe330d260` 与
  `/home/loch/rescene-data/dual-route-20261129T062034Z-af7fe330d260`。

## 10. 训练优化与算法比选（2026-11-29 第三轮；训练优化未采纳，恢复未观测）

进度：代码 `87203453cfc342c98516d1b729e69f533f422496`，批次 `dual-route-20261129T072946Z-87203453cfc3`，
两机同一 `git archive`（SHA `002dd6955b20603279c13e1691d28b2bd3bdce1ddf078bcfe9d21201643258d5`），统一绝对截止
2026-11-30T13:29:46Z（epoch `1796045386`）。本轮只做研究与仓库整理：生产 FAST 仍为 `fast-vggt-v1`，`VERSION`、
API/Web/客户端/Worker/OSS、生产 5090 均未触碰；训练优化与 COLMAP 恢复都没有晋级。

### 10.1 身份与口径

- 环境锁：4090 `fb5aee5ae6c0112ae792f5d64232c089405d51b83bb0c4b422bd20f709ba691d`、
  A100 `a1df68c67c0ec4650fc2d614a180f54d062f5a5a316fd87f23ac6d2afdf577ba`；两机 `source_tree_sha256` 同为
  `46e1c092…`，脚本身份由 `source_commit` 固定。
- `fixtures.json`：4090 `48568702…`、A100 `142eada6…`。输入为 4090 golden-kitchen/playground 各 12 张连续帧
  （验证 3/2 源）、A100 delivery_area/playground 各 80 张（4 相机 × 20 连续时间戳，验证 8 源）；A100 批次
  `frozen.json` 的 `160`/`250` 与原 `eth3d/ready` 逐字节未变，`subsets["80"]` 指向连续窗口。
- 训练优化两臂只差 `overrides={"gsplat_packed":true,"gsplat_train_workers":4}`；路线、场景、seed、7000 步、
  同一 sparse 几何输入完全相同。每对 base/opt 的 `selection` 哈希一致、train/val 不相交
  （`preflight/verify-summary.json`：4090 `8abf6dcc…`，12 spec/6 组；A100 `eb0e0b82…`，13 spec/6 组；两机 `failures=[]`）。
- `peak_scope`：路由臂与训练优化臂取 supervisor `peak_owned_gpu_mib_sampled`（整棵 trial 进程树，含 VGGT 几何），
  `peak_vram_mb` 只是 gsplat 训练器口径；MV 臂只有 `peak_vram_mb`。表中逐项标注，不跨口径比较、不跨设备排名。
- 100 步只作覆盖/资源/失败证据，不作质量结论；MV 为 **filtered** 几何，`raw_p90_within_4px=false` 与指标同时出现，
  不写成原始几何通过或生产替换。

### 10.2 路由对比（4090 golden-kitchen 12，1600 px，seed 42）

| 臂 | PSNR | SSIM | LPIPS | 注册/验证 | wall s | peak_owned MiB | peak_trainer MiB | PLY/SPZ 点 |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| VGGT `fast-vggt-v1` | 16.120 | 0.3378 | 0.3652 | 12/12、3/3 | 219.2 | 15362 | 965.8 | 600219/600219 |
| COLMAP global | 13.552 | 0.3202 | 0.6458 | 12/12、3/3 | 184.7 | 1236 | 592.8 | 356518/356518 |

两个 7000 步试次都 `trial_validation.valid=true`、`final_step=6999`、PLY/SPZ 点一致。COLMAP 只快 34.5 s，但 PSNR −2.57 dB、
SSIM −0.018、LPIPS +0.281（`comparison.psnr_delta=-2.5688`），门禁 `golden-kitchen-s42` 三项质量失败，**route 不采纳**。
100 步（只作覆盖/资源证据）：VGGT `14.287/0.3791/0.6691`（43.4 s，peak_owned 15400）、COLMAP `13.877/0.4487/0.8944`
（17.1 s，682）；playground 12 的 VGGT 为 `degraded`（`15.341/0.5853/0.7558`，90.5 s，12686）、COLMAP 为 `algorithm`
（14.1 s，388），两者都停在 100 步，不进入 7000。

### 10.3 训练优化（4090 golden-kitchen 12 与 A100 delivery_area 80，base vs packed/4 workers）

4090：

| seed | 臂 | PSNR | SSIM | LPIPS | wall s | peak_owned MiB | 门禁 |
|---|---|---:|---:|---:|---:|---:|---|
| 42 | base | 15.764 | 0.3461 | 0.4322 | 216.4 | 15370 | — |
| 42 | opt | 15.741 | 0.3402 | 0.4447 | 217.2 | 15362 | fail：LPIPS +0.0126 |
| 43 | base | 16.017 | 0.3425 | 0.3739 | 214.9 | 15400 | — |
| 43 | opt | 16.145 | 0.3412 | 0.3750 | 215.1 | 15478 | fail：资源未改善（wall +0.2 s，peak +78 MiB） |
| 44 | base | 16.198 | 0.3445 | 0.3782 | 213.8 | 12686 | — |
| 44 | opt | 16.228 | 0.3488 | 0.4094 | 217.3 | 12686 | fail：LPIPS +0.0312、资源未改善 |

A100：

| seed | 臂 | PSNR | SSIM | LPIPS | wall s | peak_owned MiB | 门禁 |
|---|---|---:|---:|---:|---:|---:|---|
| 42 | base | 19.631 | 0.7895 | 0.3707 | 171.3 | 28018 | — |
| 42 | opt | 19.909 | 0.7886 | 0.3717 | 172.9 | 28018 | fail：资源未改善（wall +1.6 s，peak 相同） |
| 43 | base | 19.982 | 0.7893 | 0.3588 | 171.9 | 28588 | — |
| 43 | opt | 19.710 | 0.7804 | 0.3884 | 173.5 | 28018 | fail：PSNR −0.272、LPIPS +0.0297 |
| 44 | base | 19.814 | 0.7866 | 0.3725 | 171.1 | 19422 | — |
| 44 | opt | 20.005 | 0.7862 | 0.3772 | 173.2 | 19422 | fail：资源未改善（wall +2.1 s，peak 相同） |

两臂 A100 `photometric_step=6999`、80/80 注册。`peak_owned_gpu_mib_sampled` 在 base/opt 之间相同（28018/19422），
因为峰值由 VGGT 几何决定，打包训练器不改变它；`peak_vram_mb` 的差值也不构成可采纳收益。

### 10.4 MV filtered 几何（4090 golden-kitchen 12，4 px 过滤）

MV-DUSt3R+ 前向固定 12 张源图、权重 `MVDp_s2.pth`（`418118dc…de97b`）与 seed 42，因此三个 seed 的几何完全相同：
561763 个原始点 → 保留 501162（89.21%），`raw_geometry_passed_4px=false`、`raw_p90_within_4px=false`，保留集最差视图 p95 3.865 px；
推理 26.7–27.2 s、`peak_memory_mib=3240`（推理器口径）。

| seed | MV 7000 PSNR | SSIM | LPIPS | train s | peak_vram_mb | 100 步 PSNR/SSIM/LPIPS |
|---|---:|---:|---:|---:|---:|---|
| 42 | 16.022 | 0.2906 | 0.3468 | 193.9 | 1318.6 | 16.465/0.3919/0.5580 |
| 43 | 16.216 | 0.2904 | 0.3421 | 197.3 | 1314.0 | 16.465/0.3919/0.5580 |
| 44 | 15.840 | 0.3066 | 0.4317 | 195.5 | 1316.9 | 16.465/0.3919/0.5580 |

本表 `peak_scope` 是 `peak_vram_mb`（训练器），不可与路由臂的 `peak_owned_gpu_mib_sampled` 比较。同视图、同 7000 步下
MV filtered 与 VGGT base 差 +0.26/+0.20/−0.36 dB；这**不能**写成 MV 几何可用或可替换：原始点云未过 4 px，MV 前向与
VGGT 几何是两个不同来源，本轮也没有对同一份几何做 A/B。`mv_geometry.json`（100/7000）与 `comparison.json`（7000）已写出。

### 10.5 A100 playground 恢复探针（COLMAP 与 BALANCED 7000）

| 臂 | PSNR | SSIM | LPIPS | 注册 | wall s | peak_owned MiB | 官方 F1 | ATE m | 旋转° | 门禁 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| COLMAP global | 26.659 | 0.9358 | 0.0895 | 80/80、8/8 | 234.8 | 1382 | 0.0 | 0.0425 | 101.24 | fail |
| BALANCED 参考 | 25.360 | 0.8684 | 0.1488 | 80/80、8/8 | 205.8 | 21912 | 0.0 | 0.0438 | 24.54 | fail |

两个 7000 步试次都 `final_step=6999`、PLY/SPZ 点一致（385198/442074），`evaluation/official.json` 为 `available=true`、
`point_metric_method=eth3d_official`、2 cm 阈值；门禁记录失败项 `artifact_to_colmap_transform` 与 `evaluation_transform`，
但保留的 `geometry_frames.json`/`metrics.json` 中两个变换的行列式分别为 24.3/5.06e-5（COLMAP）与 5.04e-4/2.75e-5
（BALANCED），均高于 1e-12，按当前代码无法复现该失败项（见 §11）。官方 F1=0 的实际原因是参考相机轨迹只有 16 cm，
尺度不可观测，**不是** artifact 变换近奇异。**`recovery_observed=false`**，不重跑、不换窗口、不用 proxy 补。100 步（覆盖/资源证据）：playground COLMAP `18.599`（104.2 s，874）、BALANCED `17.401`
（72.9 s，28018）、VGGT `degraded` `18.938`（190.6 s，35436）；delivery_area VGGT `10.305`（42.7 s，15114）、
COLMAP `algorithm`（69.9 s，862），delivery_area 停在 100 步。

### 10.6 门禁文件与结论

| 文件 | 设备 | 结果 | 主要失败项 |
|---|---|---|---|
| `evidence/route-gate-screen-4090.json` | 4090 | fail | `golden-kitchen-s42:psnr/ssim/lpips`；playground 未进入 7000 |
| `evidence/route-gate-screen-a100.json` | A100 | fail | `delivery_area-s42:candidate_100:unclassified`、`reference_unavailable`；`playground-s42:artifact_to_colmap_transform`、`evaluation_transform` |
| `training-opt-gate-s{42,43,44}.json` | 4090 | 3× fail | s42 LPIPS；s43 资源；s44 LPIPS+资源 |
| `training-opt-gate-s{42,43,44}.json` | A100 | 3× fail | s42 资源；s43 PSNR+LPIPS；s44 资源 |

- 训练优化（`gsplat_packed` + 4 workers）在 4090 与 A100 各 3 个 seed 全部失败：6 个 seed 无一满足「质量非劣且更快或峰值更低」，
  因此**不采纳**，`ProfileConfig` 默认值与生产 `fast-vggt-v1` 均未修改。
- COLMAP global 在 4090 golden 7000 有效但质量显著劣于 VGGT，门禁失败；A100 playground 7000 有效但不能变换到参考坐标系，
  官方 F1 为 0，恢复未观测。两条路线都未晋级，不进入 confirm、不部署。
- 历史 §5/§9 的分类未改写：4090 playground 仍是 `algorithm`/`degraded`，A100 delivery_area COLMAP 仍是 `algorithm`。
  本轮没有 7000 步以上的质量结论，也没有恢复案例；证据保留在
  `$WORK/{evidence,resources,specs,plans,logs,runs,preflight,mv}`，`WORK` 与 §9 同名批次约定一致。

## 11. 连续窗口对齐复核（2026-11-29，离线重算；非新 GPU 试次）

### 11.1 结论

- 连续窗口的位姿本身可用：把对齐旋转改为由相机朝向求解后，两个 7000 步试次的旋转误差从 101.24°/24.54° 降到
  1.83°/1.42°，ATE 0.0425/0.0438 → 0.0557/0.0452 m（离线重算，未写回 `metrics.json`）。
- 官方 F1 仍为 0（accuracy/completeness 均为 0），原因不是窗口几何坏了，也不是 artifact 变换近奇异，而是
  **参考相机轨迹只有 16 cm**：尺度和平移不可观测。
- §10.5 原「近奇异（首行尺度约 0.0058）」作废：首行量级不是行列式。保留批次的 `trainer_to_colmap` 3×3 行列式为
  24.3（COLMAP）/5.04e-4（BALANCED），`evaluation_artifact_to_reference` 为 5.06e-5/2.75e-5，均高于门禁阈值 1e-12。

### 11.2 证据（批次 `dual-route-20261129T072946Z-87203453cfc3`，保留产物）

| 量 | playground COLMAP 7000 | playground BALANCED 7000 |
|---|---:|---:|
| 匹配相机 | 80 | 80 |
| 时间戳 / 时长 | 20 / 1.401 s（73.7 ms 间隔） | 同 |
| 参考相机中心包围盒 | 0.159 × 0.107 × 0.114 m | 同 |
| 旋转误差（中心拟合 → 朝向拟合） | 101.24° → 1.83° | 24.54° → 1.42° |
| ATE（中心拟合 → 朝向拟合） | 0.0425 → 0.0557 m | 0.0438 → 0.0452 m |
| 官方 F1（重算） | 0.0（acc 0，comp 0） | 0.0（acc 0，comp 0） |

- 参考模型全量（958 张）也只有 1.38 × 1.98 × 0.32 m；同一时间戳四相机中心相距约 6 cm。连续窗口把可用基线从
  全量约 1.6 m 缩到 16 cm，中心-only Umeyama 的旋转与尺度同时欠定；朝向拟合能定住旋转，但定不住尺度。
- 对照 `playground-quality-baseline-250`（diverse，245 匹配相机）：旋转误差 40.48° → 18.21°，ATE 0.5757 → 0.6379 m，
  官方 F1 0.0165。diverse 也只是「勉强可测」；历史 F1 上限约 0.02 与基线尺度限制一致，不能据此断言几何正确。

### 11.3 口径与后续

- 自提交 `4c49f6b` 起，`pose_errors` 用相机朝向的 SO(3) 均值求旋转，`similarity_alignment` 新增可选 `rotations`
  并校验正交性；`pose_rotation_error` 与更早的表不可混用。
- 连续窗口继续用于训练/光度对照，不作为几何验收依据；官方 F1 只在 diverse 子集报告，并注明参考基线尺度。
- 扩到 40 时间戳（160 帧 ≈ 2.8 s）按 1.4 s/16 cm 线性外推只有约 30 cm（估算），仍不足以稳定尺度；若下一轮要做
  几何验收，fixture 必须覆盖整段采集，或改用 rig 标定外参约束尺度。
- 更大帧数/更高分辨率的训练优化对照不依赖上述几何基线（门禁为 PSNR/SSIM/LPIPS/注册/资源），但需要重建 A100
  批次环境：`$WORK/root` 已在本轮清理中删除，评测器二进制保留在 `/home/loch/ReScene/third_party/multi-view-evaluation/build/`
  （SHA-256 `0065594…`，与批次记录一致）。

## 12. 160 视图连续窗口与训练优化复核（2026-11-29 第三轮；A100 单机，未部署）

### 12.1 输入与口径

- 新批次 `dual-route-20261129T093301-9022d7709652`，源码提交 `9022d77`；`delivery_area` 连续窗口扩到
  40 时间戳 = 160 视图（约 2.8 s，73.7 ms 间隔），验证 8/8；`playground` 同配置只建 fixture，未训练。
- 相对 §10 的唯一变量是窗口长度；spec 追加 `max_frames=160`（`fast` profile 默认 80），base/opt 同值。
- 评测沿用 §4 光度/资源口径；按 §11 的结论，160 视图的参考相机基线约 30 cm（线性外推），官方 F1 仍不作为
  本臂门禁，也不宣称几何恢复。

### 12.2 100 步 screen（seed 42）

- `TRIAL_VALID`，`final_step=99`，160/160 注册、验证 8/8；几何阶段 63.3 s，整轮 85 s，160 视图在 40 GB 卡上可行。

### 12.3 7000 步配对（3 seed，`photometric_split=val`，step 6999）

| seed | base PSNR/SSIM/LPIPS | base wall / 采样峰值 | opt PSNR/SSIM/LPIPS | opt wall / 采样峰值 | 门禁 |
|---|---:|---:|---:|---:|---|
| 42 | 18.453 / 0.7470 / 0.4369 | 209.0 s / 25,290 MiB | 19.696 / 0.7715 / 0.3690 | 212.4 s / 25,290 MiB | fail：仅资源 |
| 43 | 19.211 / 0.7666 / 0.3890 | 211.9 s / 32,698 MiB | 19.913 / 0.7841 / 0.3477 | 213.6 s / 32,698 MiB | fail：仅资源 |
| 44 | 20.020 / 0.7826 / 0.3550 | 209.4 s / 25,290 MiB | 18.969 / 0.7602 / 0.4126 | 214.2 s / 32,698 MiB | fail：PSNR/SSIM/LPIPS + 资源 |

- 3/3 fail：s42/s43 质量非劣（甚至更高，但 seed 间基线本身波动约 1.6 dB），失败项是 wall 增加 1.6%/0.8%、
  采样峰值不变；s44 质量与资源同时失败（PSNR −1.05 dB）。
- 与 §10.6 的 80/12 帧结果一致：`gsplat_packed` + 4 workers 在 160 帧仍未换来更短 wall 或更低峰值，**不采纳**；
  `ProfileConfig` 默认值与生产 profile 未修改。

### 12.4 边界与证据

- 本臂只覆盖 A100 `delivery_area`；4090 24 帧、2000 px 分辨率与 `playground` 7000 步未运行。
- 证据：`$WORK/{fixtures.json,archive/environment-lock.json,specs/training-opt/**,plans/training-opt/**,resources/**,runs/**,evidence/summary.json,training-opt-gate-s{42,43,44}.json,logs/**}`，
  `WORK=/home/loch/rescene-data/dual-route-20261129T093301-9022d7709652`。

## 13. 高分辨率与 24 帧补跑（2026-11-29 第四轮；A100 2000 px、4090 24 帧；未部署）

### 13.1 批次与口径

- 同一提交 `9c16213` 的 `git archive`：A100 `dual-route-20261129T101020Z-9c16213b0184`（delivery_area 80 视图，
  `preprocess_max_side=2000`、`max_frames=80`），4090 同名批次（golden-kitchen 24 视图，1600 px、`max_frames=24`）。
- 两台相对各自上一轮的变量分别是分辨率与帧数；base/opt 的差异仍只有 `gsplat_packed` 与
  `gsplat_train_workers=4`；门限沿用 `summarize_vggt_training_opt.py`（PSNR −0.20 dB、SSIM −0.01、LPIPS +0.01、
  验证注册率 −0.02；资源须更快或峰值更低）。
- 两台 100 步 screen 均为 `TRIAL_VALID`：A100 80/80、8/8（几何 63 s）；4090 24/24、3/3。

### 13.2 A100 2000 px（delivery_area，7000 步）

| seed | base PSNR/SSIM/LPIPS | base wall / 采样峰值 | opt PSNR/SSIM/LPIPS | opt wall / 采样峰值 | 门禁 |
|---|---:|---:|---:|---:|---|
| 42 | 20.140 / 0.7968 / 0.3598 | 179.3 s / 32,638 MiB | 19.764 / 0.7862 / 0.3846 | 182.2 s / 19,422 MiB | fail：PSNR/SSIM/LPIPS |
| 43 | 20.110 / 0.7908 / 0.3601 | 180.0 s / 19,422 MiB | 20.129 / 0.7900 / 0.3527 | 182.5 s / 19,422 MiB | fail：资源 |
| 44 | 19.442 / 0.7825 / 0.3601 | 178.9 s / 19,422 MiB | 19.253 / 0.7841 / 0.3797 | 182.2 s / 19,422 MiB | fail：LPIPS + 资源 |

- s42 的采样峰值 32,638→19,422 MiB 是同 seed 采样相位差异（其余五轮均为 19,422 MiB），不记作优化收益。
- wall 一律变慢 1.4–1.8%；质量在 s42/s44 回退，s43 基本持平。

### 13.3 4090 24 帧（golden-kitchen，7000 步）

| seed | base PSNR/SSIM/LPIPS | base wall / 采样峰值 | opt PSNR/SSIM/LPIPS | opt wall / 采样峰值 | 门禁 |
|---|---:|---:|---:|---:|---|
| 42 | 13.441 / 0.4104 / 0.4716 | 207.8 s / 13,338 MiB | 14.054 / 0.4109 / 0.4458 | 212.5 s / 13,338 MiB | fail：资源 |
| 43 | 14.693 / 0.4005 / 0.3810 | 211.3 s / 16,074 MiB | 14.646 / 0.4184 / 0.3937 | 211.3 s / 13,338 MiB | fail：LPIPS |
| 44 | 13.079 / 0.4012 / 0.4853 | 208.2 s / 13,338 MiB | 14.863 / 0.4119 / 0.4057 | 211.2 s / 13,338 MiB | fail：资源 |

- wall 变慢 1.5–2.3%，采样峰值无稳定下降；s43 的 LPIPS +0.013 超出容差。
- 该场景 24 帧的 PSNR（13–15 dB）明显低于 12 帧基线，24 帧在这里没有质量优势，只作训练优化对照，不与 §5 的
  4090 12 帧数据混合排名。

### 13.4 结论

- 2000 px 与 24 帧两个新维度仍是 3/3 失败；加上 §10（80/12 帧）与 §12（160 帧）的 9 个配对，共 15 个 seed 配对
  无一满足「质量非劣且更快或峰值更低」。
- 维持不采纳：`ProfileConfig` 默认值与生产 `fast-vggt-v1` 未修改；本轮未跑 MV、官方 F1 或路线比选，不改变
  §5/§9/§11 的分类。
- 证据：两台同名的 `$WORK/{fixtures.json,archive/environment-lock.json,specs,plans,resources,runs,evidence,training-opt-gate-s{42,43,44}.json,logs}`；
  `$WORK` 见 §13.1。

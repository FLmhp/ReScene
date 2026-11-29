# 双 GPU FAST 几何路线研究与生产切换

规划基准 `2ad3125`，分支 `codex/dual-gpu-fast-colmap`。**本轮仅文档与分支代码，未运行 GPU 试次、官方评测或门禁；
对生产 5090 只做过只读 SSH/GPU/进程检查，未变更生产、未提交任务；未部署客户端或改版本。** 生产身份未确认；
未标“历史实测”的数字均非本轮观测。

## 0. 证据分级

| 标签 | 含义 |
|---|---|
| 历史实测 | 上一轮已落地产物（§5），本轮未重跑 |
| 分支代码 | 已写入工作树、未在 GPU/生产上执行，不代表可用 |
| 连接观测 | SSH/网络层，仅证明可达性 |
| 初步只读 | 现有资产的 CPU 对照；非新批次 pin、非 GPU 结果 |
| 未运行 / blocked | 无产物；不得写成通过或用旧数据补数 |

## 1. 候选与不可变边界

- 候选 `fast-colmap-sparse-v1`：FAST + `geometry_backend="colmap"`、`use_bundle_adjustment=True`；其余继承 FAST
  （80 帧、1600 px、7000 步、sparse 初始化、`SIMPLE_RADIAL`、独立内参、incremental mapper、dense/MVS/meshing 关闭）。
- 对照 `fast-vggt-v1` 为现行默认；`balanced-vggt-reference-v1` 只在原 FAST 真实算法失败时作同机非劣性参考。
- 入口（分支代码，未验证）：`config.py::fast_geometry_config(backend)`；实验规格顶层 `fast_geometry_backend`
  仅供 FAST 试次，旧规格哈希不变；`PROFILES` 与通用 `with_overrides` 不动。
- 选 COLMAP 因其已在生产引擎路径，不引入新权重/环境；它尚未获胜，只有 §4 门禁能触发切换。

## 2. 路由与恢复约束（分支代码，未运行）

- 路由只读 Worker 环境 `RESCENE_FAST_GEOMETRY_ROLLOUT`：未设置/`vggt` → 旧路线；`colmap` → 全部 FAST；
  `canary:<uuid>[,…]` → 精确 job ID；非法/空值 `ValueError`，Worker 在领取租约前退出。API、用户输入、job JSON 不能决定路由。
- 恢复时先读 checkpoint `config.json`：必须 `name="fast"`、`geometry_backend∈{vggt,colmap}`、`dense_reconstruction=false`；
  不符则拒绝复用，不覆盖归档、不拼接产物。已恢复路线优先于当前开关。
- COLMAP 空点失败，不得进入 VGGT 的 empty-sparse 回退；生产降级不自动切回 VGGT，由切换事务回滚 Worker。
- `benchmark.json`/`metrics.json` 在有键时记录 `geometry_route`，旧输出不新增空值。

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

## 4. 评测与门禁

- 验证图可参与几何位姿，但不得进入 gsplat 优化；报告写 photometric holdout。`allow_missing_validation=false`；
  每个验证图必须同时有渲染和真实 sparse 支持，少一张即该格不成立。
- A100 官方评测复用 `scripts/evaluate_large_study.py`（`--frozen-root` 指向 `ready`，`--scene` 显式），2 cm F1；
  必须 `available=true`、`point_metric_method="eth3d_official"`、threshold=0.02、评测器/MLP/参考模型身份一致，
  `evaluation_registered_images` 等于全部已注册相机。4090 只做 photometric/覆盖，不借 80 图真值。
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

### 5.6 本轮初步只读对照（A100 既有资产，非新批次 pin、非 GPU 试次）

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

## 6. 本轮状态：初步预检与未运行项

- 无新 GPU 试次、无官方评测、无 `screen`/`confirm` 门禁 JSON、无 fixture 或新环境锁、无批次目录。
- 分支 PR CI 仅 4 个既有基线 Ruff-format 文件失败；未运行本地测试。
- 生产侧只做只读 SSH/GPU/进程检查：未变更配置/服务/数据，未提交 golden 任务或使用生产 API/Worker/OSS/staging；
  未部署客户端，`VERSION` 未改；生产身份未确认。
- 连接/只读观测：A100 (`locx.top`) → hostname `debian13`、A100-PCIE-40GB 40960 MiB、`/home/loch/rescene-data` 余 88G、
  `nvidia-smi` 无 compute 行、历史 `.gpu.lock` inode 665093；5090 → `autodl-container-a98141bf32-4768cb53`、RTX 5090 32607 MiB、无 compute 行；
  研究别名 `xwj` SSH 在认证前显式关闭，设备身份未确认。
- 上述仅说明连接与可见状态；不证明 GPU 锁可用、环境身份、Worker/生产身份、staging、队列或试次就绪；相关步骤仍未运行。

## 7. 生产激活前置条件（未执行）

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

# 双 GPU 几何路线优化、替换与生产切换

## Context

在上一轮 A100/RTX 4090 实测基础上，完成原因复盘、下一阶段双卡训练、几何路线替换及生产交付。规划基准 `2ad3125`；`docs/A100_LARGE_DATASET_TRAINING_REPORT.md` §8 为历史证据，不是本轮 GPU 或生产状态。两张卡位于不同主机，按独立试次并行调度，不跨机做 DDP、不混排原始速度或显存。

从 `2ad3125` 或其审阅后的目标分支新建独立 worktree；当前工作树已有未提交的 A100/MV 原型和测试，不能一并带到发布提交。本方案只依赖基准提交已有的 v3、supervisor、官方评估与 `--write-environment-lock`；保留这些旧修改原样。

### 本轮结论与反思

- A100 14 个基线槽位进入终态；原始 summary 有 7 个 `valid=yes`、2 个 `no`、5 个 `—`，不能混用报告的另一种验收分类。三条候选、六个开发场景臂均未过门禁；唯一有可用配对的 `balanced-track64k` 在 delivery_area 上 −0.434 dB、耗时比 0.995，不晋级。没有 seed/留出确认。下一轮从每个 `spec`、`trial_validation`/`trial_failure`、`official`、`resources` 重建一个逐条结果表，缺证据不是成功。
- 4090 golden-kitchen 12 图配对、7000 步：filtered MV 相对 VGGT 约 +1.27 dB PSNR、−0.0853 LPIPS、−0.0546 SSIM、约 +23% 总耗时；双方都 12/12 注册、验证 3/3。仅一场景，有过滤且原始 `raw_p90_within_4px=false`；playground 的默认 8/12 图 VGGT 降级，低置信探索的 MV view 6 在 4 px 后 0/5。不能以滤点后的单景指标替换默认路线；不重跑已知失效配置或降低几何门禁。
- delivery_area QUALITY 250 的 PSNR 21.94 dB、250/250 注册与官方 2 cm F1=0 同时成立；ATE 约 1.93 m。先验证评测映射、坐标和几何，再下训练结论；不把图像分数当成几何真值，也不把 F1 低的原因直接归咎于对齐。4090 上历史显存是训练器自报，下一轮同时记录进程树采样峰值和训练器峰值。

## Approach

### 1. 固定唯一替换候选与回退边界

- 对照 `fast-vggt-v1` 为现行 FAST；候选 `fast-colmap-sparse-v1` 用现有 COLMAP incremental SfM 直接取代 FAST 的 VGGT 几何，不等待 VGGT 失败再串行跑双引擎。保持 FAST 的 80 帧上限、1600px、7000 步、sparse 初始化、原训练参数和图片/视频 matcher 选择；`SIMPLE_RADIAL`、独立内参、禁用 dense/MVS/meshing。BALANCED 和 QUALITY 不变。选择现有 COLMAP 而非 MV：它已经是生产引擎路径，且不引入新权重、CUDA 环境或多参考推理依赖；上一轮 MV 只证明窄场景可行。COLMAP 不是已获胜路线，只有下文门禁可触发切换。
- 实验和生产复用 `src/rescene/pipeline.py::run_pipeline` 的 `config_override` 以及 `src/rescene/backends.py::colmap_command`；继续使用已有 gsplat、OSS、租约和 checkpoint。不得把 `scripts/mvdust3r_4090_queue.py` 引入生产、把历史普通用户数据推给实验主机、修改 API/ProfileName/客户端 schema，或降低 4 px 的实验门禁换取通过。
- 对实验试次不允许 matcher retry、路线回退或 OOM 降级的结果参与晋级；失败保存其真实原因。生产候选保留现有 COLMAP matcher retry 的降级契约，但不自动切回 VGGT；出现降级或错误由切换事务回滚 Worker，避免在同一任务混跑几何。
- `geometry_route` 记录选中的初始路由；同一路线的 matcher 或训练降级以 `degraded` 显式记录，不能只看标签认定成功。

### 2. 验证评测口径后再消费 GPU

- 在新试次根目录固化源码 commit/归档 SHA、每台设备运行时与模型清单、公开素材 SHA、冻结 source ID 和验证 ID、ETH3D `selected_source_origins`、官方评测器/参考模型/MLP SHA。通过 `scripts/route_experiments_v3.py SPEC --preflight`，比较同组两臂完整 `selection`，每一个验证图都必须同时有渲染和真实 sparse 支持；新规格 `allow_missing_validation=false`。几何可使用验证图估位姿，但验证帧不得进入 gsplat 优化；报告明确这是 photometric holdout，不是假装完全未知相机。
- 复用 `scripts/evaluate_large_study.py` 与 `src/rescene/evaluation.py`；A100 的 `--frozen-root` 指向 `ready`（读取 `<scene>/frozen.json`，试次尺寸使用同文件 `subsets["80"]`）；4090 的 12 图只做 photometric/覆盖，不借用 80 图真值分数。`--scene` 显式指定。检查冻结源 `selected_source_origins` 一对一命中 reference 模型图像；复用 `pose_errors` 跑 reference→reference 和已知非平凡 Sim(3) 正对照。检查 `artifact_to_colmap`、对齐帧、变换有限可逆与官方评测器 SHA；评测器缺失、映射不全或对照不通过，先修评测再报告，禁止用 proxy 升级。候选/基线同为 sparse-only，官方 2 cm F1 比较同类型的最终 Gaussian PLY，不与历史 QUALITY `dense/fused.ply` 混比。

### 3. 做同一条候选路径，生产默认保持原样

1. 在 `src/rescene/config.py` 加 `fast_geometry_config(backend: str) -> ProfileConfig`。`"vggt"` 返回 `profile_config("fast")`；`"colmap"` 返回其 `replace(..., geometry_backend="colmap", use_bundle_adjustment=True)`（其余值包括 `dense_reconstruction=False` 继承）；其他值 raise `ValueError`。不改 `PROFILES`，不把 backend 放进通用 `with_overrides`。在 `scripts/route_experiments_v3.py::trial_config` 加仅供试次的顶层 `fast_geometry_backend`（缺省 `"vggt"`，若非 FAST 且键存在则拒绝），先解析 helper，再复用原 overrides 和 `steps`；`spec.config_hash` 已含配置与规格，不改变旧规格的哈希。
2. 在 `src/rescene/job.py` 加 `worker_fast_geometry_backend(job_id: str | None = None) -> str`。仅从受保护的 Worker 环境读取 `RESCENE_FAST_GEOMETRY_ROLLOUT`：未设置或 `vggt`→旧路线；`colmap`→全部新 FAST；`canary:<id>[,<id>…]`→仅名单精确命中的 job ID（必须是非空、无重复、标准小写连字符 UUID，不允许空段、空白或其他 token；`job_id=None` 只校验并返回 `vggt`）。空字符串和其他值均报 `ValueError`。`src/rescene_worker/main.py::load_config` 先调用无 ID 版本，配置错误在领取前退出。API、用户输入、job JSON 新填的 backend 字段一律不能决定路由。
3. `run_job_spec` 只对 FAST 生效：无 resume 用 helper；`force_resume` 或 spec 的 `resume` 为真时，在调用流水线覆盖 `config.json` 前读恢复结果的 `config.json`，要求 `name == "fast"` 且 `geometry_backend ∈ {"vggt","colmap"}`、`dense_reconstruction is False`；旧 VGGT checkpoint 本就包含这些字段，已恢复的路线优先于当前开关。checkpoint 的 config 缺失、损坏或不兼容时拒绝继续复用，不覆盖归档、不拼接产物；本来就由 `execute_attempt` 判定归档损坏并清空后重新起跑的走现有 cold-start 逻辑。`benchmark.json` 附 `geometry_route`（`fast-vggt-v1` 或 `fast-colmap-sparse-v1`），`collect_metrics` 只在 benchmark 有键时复制到 `metrics.json` 供已发布指标核对；旧输出无新增空值。候选侧 COLMAP 即使空点也不得进入 VGGT 的 empty-sparse 回退：将 `run_pipeline` 的该回退显式限定 `geometry_backend == "vggt"`。识别后的 Worker 保留原 checkpoint 接口及 fencing；在回滚到旧代码前先处理所有可能仍需恢复候选 checkpoint 的任务。
4. `scripts/verify_release_artifacts.py` 在现有 SHA/manifest 核验之后增加可选 `--expect-geometry-route {fast-vggt-v1,fast-colmap-sparse-v1}`；`verify_job` 增加 keyword-only `expect_geometry_route: str | None = None`。指定时强制 job profile 为 `fast`、metrics 的 route 精确匹配、存在 `degraded` 且为 null、`photometric_step==6999`、`photometric_split=="val"`、`validation_registration_rate==1.0`，否则 `VerificationError`；输出 JSON 补已验证的 route 和覆盖。未给参数时老调用和历史结果/输出键不变。给 `tests/test_release_artifacts.py` 加 valid 与 route mismatch 的消费端测试；不记录认证 token 或签名 URL。

### 4. 两主机并行，各自在同机完成配对

- 新批次命名 `dual-route-<UTC>-<commit12>`；A100 `locx.top` 使用 `/home/loch/rescene-data/<批次>`；4090 使用原研究主机的 `/root/autodl-tmp/<批次>`（原 `/root/autodl-tmp/rescene-mv4090` 只读）。源码取审阅后的同一完整 commit 的 `git archive`，各用独立目录、原已验证 ReScene runtime（不是 MV venv）、现有同用途模型；核对实际 `torch`/CUDA/pycolmap/gsplat/驱动及模型和仓库提交；版本不匹配只保留同机配对，环境变化则整对重采。任何一台未提供访问、磁盘、模型或运行时就绪证据就标 `blocked`，另一台可完成分配阶段，但不得把其成绩填给缺席设备。不得接入生产 API/Worker 或用生产素材。新批次开始至少 20 GiB 空闲，trial 预算 5 GiB、监督器按实际磁盘硬门限停；不自动删旧数据。不并行下载/编译与计时。两台从同一个开始 UTC 取绝对截止 `start + 30*3600`，阶段不重置，保留日志/计划。
- A100：`delivery_area`/`playground` 80 张、冻结验证 8 张，各臂 seed 42 先 100 步，再 7000 步。RTX 4090：golden-kitchen 12 张及 playground 12 张，原报告对应 `input_manifest.json`/`photometric_selection.json` 的源图、顺序和验证源原样冻结（golden 3 张、playground 2 张），各臂 seed 42，先 100 再 7000。用公开源文件创建仅包含该冻结集合的目录，保留源 ID（不根据后端挑图），重核 SHA；缺历史原物或 SHAs 时停这一格，不换成别的场景或静默改划分。4090 不上 80-view VGGT，不按 OOM 默降为 8；A100 优先大场景验证，4090 优先快速回归。
- 每组固定顺序：先两臂 100，候选不满足完整性则停止该场景长跑；对照 100 合格方进行其 7000。对照仅在真实算法失败（非资源/运行环境/执行失败）且候选 100 合格时，增加同机 `balanced-vggt-reference-v1`，只把 BALANCED 步数设 100/7000、`max_frames`/`frame_limit` 设冻结大小（12 或 80），其余参数保留；它必须通过同样完整性且只充当非劣性参考，不冒称 FAST 胜负。相同场景依实际运行状态选择对照；没有有效对照时不晋级，不把失败臂的时间当比例分母。不扫描 depth 阈值、不对同一失败 spec 自动重跑。100 步用于捕获覆盖、空点、OOM 和导出错误，不用它的 PSNR 选生产路线。
- A100 两场与 4090 两场的 seed 42 完成且门禁全过后，A100 补两个开发场景各 seed 43/44（80 张不换冻结划分）和 `terrains`/`forest` 各 seed 42（80 张，留出集不得提前调参）；4090 同一阶段复核两个 12-view 场景各 seed 43/44。确认用相同的 100→7000、对照回退和门禁。未完成/超时不当作通过。几何/训练实行单 GPU 单试次；任意一台局部失败仍可完成另一台正在跑的独立试次。
- 新增 `scripts/dual_gpu_route_study.py` 作为小范围批次适配器（旧 `a100_large_study.py` 的候选与门限不改）：以 `--work-root PATH --fixtures PATH --stage screen|confirm --action plan|gate` 为接口。`--fixtures` 接受 `eth3d_root`（A100 的 `eth3d` 路径，4090 为 null）和 `scenes`（以场景 ID 为键，每项 `path`、`selected_sources`、`source_sha256`、`validation`，其中 `validation.sources` 是 `discover_images` 的零基索引，顺序必须匹配冻结验证来源），以及 `device`（`a100` 或 `4090`）与完整 `source_commit`。A100 manifest 直接取现有 `subsets["80"]`，4090 从已核验的公开源工作副本按上述规则生成。`plan` 复用 v3 完整规格（`profile`、`steps`、`seed`、`frame_limit`、`keep_artifacts=true`、输入与环境 SHA、固定划分）；准入逻辑只为本阶段达条件的腿生成下一波 plan，每波新建不覆盖。trial 名 `<scene>-<views>-<route>-s<seed>-<steps>`，`repeat=1`，显式写入 `expected_write_bytes=5368709120`、`wall_estimate_seconds=600`（100）或 `2400`（7000）。`gate` 产出 `$work/route-gate-<stage>.json`，含所有应跑/未跑粒度与具体失败原因，只有全部必需条目通过才返回 0。无结果/无有效参考/环境不一致/超时各自独立列出，不用旧结果补数。每波 supervisor 复用已有 `--locked --deadline-epoch` 与进程树统计；运行前判定无外部 compute，选用该主机既有研究锁（A100 原 v1 的 `.gpu.lock`、4090 原 `D/.gpu.lock`），不得创建并行使用的第二把 GPU 锁。
- `plan` 每次仅输出一波：`screen|confirm` 内依次 fresh 100 主配对、需要的 BALANCED 100 和有资格的 7k、最后（只在 FAST 100 合格但 FAST 7k 真实算法失败且候选 7k 合格时）该格 BALANCED 100/7k。不跳过运行中的已发放 spec；波次编号从 01 单调递增，未执行的已有波次原路径返回，不覆盖计划。每条 spec 显式 `retain_frozen_sources=true`、`allow_missing_validation=false`。只从同一身份已落地的 `trial_failure`/`degradation`/geometry stage 和日志认原因：允许确定的 `empty_sparse`、BA/注册失败、`frozen_views_missing` 或训练非有限/无梯度等算法失败；包装 `algorithm` 本身不够；OOM、外部 PID、时限、损坏归档、依赖或不明命令错误不能触发参考替换。每波 supervisor 结束后将缺结果记为执行错误或未执行，不重投失败试次。`gate` 校验待读 spec SHA、run config hash、`environment.json` 的源码/权重身份、`resources.valid` 及 `gpu_samples>0`；`confirm` 额外核对本机 `route-gate-screen.json` 已通过且同批。`恢复旧 FAST 失效格` 按两机四个 screen 格合并一次，不要求每台独占成功案例；没有恢复案例就不进入确认。
- `--write-environment-lock` 每台每批只执行一次，不覆盖既有锁。记录实际依赖版本和驱动，每波比对锁与环境；同机必须相同。4090 若现存目录为 `system-libs/usr/lib/x86_64-linux-gnu` 而非 `runtime/system-libs/...`，把其追加到 `LD_LIBRARY_PATH`，不改安装，运行前实际导入 torch、pycolmap、gsplat、spz。

### 5. 决定准入，不按结果改阈值

- 每个 7000 步候选：`trial_validation.valid=true`、无 degradation/OOM、`photometric_step=6999`、val IDs 与 preflight 完全一致、完整 8/8 或对应 3/3、2/2 真实 sparse+render，PLY 与 SPZ 可重载且点数一致，`registration_rate≥0.95`。`total_seconds` 和 supervisor 的 `wall_seconds` 都须正有限；显存至少有整体有效采样且记录 `peak_owned_gpu_mib_sampled` 与训练器自报，取两者较大，小于等于 A100 37 GiB、4090 22 GiB。采样无数据、采样运行有外部 compute、或两个口径单位/环境不明确，不能只拿训练器峰值或 0 通过。
- 对同机健康参考逐场景逐 seed：候选 `PSNR≥ref−0.20 dB`、`SSIM≥ref−0.01`、`LPIPS≤ref+0.01`、注册率 `≥ref−0.02`、候选 `total_seconds` 和 `wall_seconds` 各 `≤1.15×ref`；所有量均必须有限，不按设备或场景做均值冲抵。对于原 FAST 不可用的格，真实收益是从无有效输出恢复到满足此门禁（不主张加速）；全矩阵至少一格原 FAST 真实失败且候选通过，否则不为没有观测收益的路线扩大生产暴露。另报每个阶段耗时 P50/范围，结合 100/7000 峰值优化后续 GPU 分配，但不在同批加训练器变量。
- A100 7000 步候选及所用参考必须有 `available=true`、`point_metric_method=eth3d_official`、`threshold=0.02`、同官方程序/真值身份，`evaluation_registered_images` 等于该试次全部已注册相机数；候选正式 F1 `≥max(0.005, refF1−0.005)`，平均姿态旋转误差 `≤min(10°, ref+2°)`；`pose_ate/参考冻结相机中心包围盒对角线` `≤min(0.10, ref+0.01)`，分母为全冻结源的参考相机中心范围，必须有限且非零。不把未知或 proxy 当成真值。上一轮候选门限不作回溯修改，新门限只用于本替换。两阶段及生产卡门禁有一条失败，保留旧路线且不部署候选到生产队列。

### 6. 在实际生产卡上验证版本，然后逐步接管

1. 把通过代码验证的精确提交送 `codex/dual-gpu-fast-colmap` PR；通过 `check.yml`、代码审阅及步骤 4–5 双设备证据后，只部署当前生产 Worker，不发客户端版、不修改 `VERSION`、API/Web/Compose、Caddy、生产数据库 schema 或 OSS 策略。提交与镜像/运行身份按 `CONTRIBUTING.md` 分开记录。通过已配置 SSH `soloeternity-root`（公网）及 `rescene-5090`（GPU）核对现网版本、实际 GPU、当前 Worker PID 与 `RESCENE_ROOT`、`RESCENE_DATA_ROOT`、锁和队列；别名指向未知实例、GPU 不在线、CI/生产权限不足或已存在他人 drain 时，不接管现场。研究 A100/4090 永不加入生产队列。
2. 用同一完整 Git SHA 生成一次 `git archive --format=tar.gz` 和 SHA-256；上传并校验后解包到 5090 新目录 `/root/rescene-worker-<commit12>`，保持旧根/旧配置原样。`chmod 0755 workerctl scripts/workerctl`；链接现有 `.venv`、`third_party`、`.tools`、`.compat`，建立独立 `.cache/`，只按需链接既有 `.cache/models`、`.cache/torch`、`.cache/huggingface`（目录实际存在才链接）。生产模式与旧代码共享原 `RESCENE_DATA_ROOT`、`state/worker.lock` 和 `.gpu.lock` inode；`NEXT/.gpu.lock` 链接到已核对的旧根锁，禁止在活动任务时移动锁。创建 0600 的独立 `NEXT/worker.env`，使用受保护凭据引用，不复制 token 到包；设 `PYTHONPATH=$NEXT/src` 的字面绝对路径并验证 `rescene.__file__`/`rescene_worker.main.__file__` 确实来自 `NEXT/src`，不重新绑定共享 `.venv`。以下所有控制命令均显式指定所操作 Worker 的 `RESCENE_ROOT` 和 `RESCENE_DATA_ROOT`；使用只属于本次切换的独立运维锁互斥串行，不能持有 GPU 锁启动 Worker（GPU 锁仅用于空闲探测/离线实验）。
3. 先在已配置、具有真实 PostgreSQL 和独立私有 OSS 的受控 staging 演练；API 镜像/迁移版本与线上相同，使用隔离主机/DB、独立 worker token、不可写生产 Bucket 的凭据。没有可用隔离环境则停在 `staging_blocked`，不得对客户任务注入故障。用 5090 验收；没有备用 5090 时在维护窗口 drain/等生产活动租约结束/stop 后运行 staging Worker，共用物理 GPU 锁但使用独立 `RESCENE_DATA_ROOT`，从受保护的 staging `worker.env` 加载隔离 API/凭据。演练结束 drain/stop staging 后无条件恢复原生产 Worker。`vggt` 与 `colmap` 各跑 25 张公开 Kitchen 图及固定视频；原图按文件名序解码为从 0 开始的 `%06d.png`，用同 runtime 的 ffmpeg 执行 `ffmpeg -framerate 2 -start_number 0 -i '%06d.png' -vf 'pad=ceil(iw/2)*2:ceil(ih/2)*2' -c:v libx264 -pix_fmt yuv420p kitchen.mp4`，对齐现有 2 fps 取帧。冻结两臂输入 SHA，从 staging 私有训练 checkpoint 读取 `photometric_selection.json` 比对；不读客户数据。均到 step6999，满足步骤 5 非 ETH3D 质量/实际 staging split 完整性门禁和 28 GiB 上限；`nvidia-smi` 0.5 秒 compute-app 样本求 Worker 子树峰值、wall 取真实 Worker 接手到完成，确认无外部 PID；80 张和留出由 A100 验证。做一次 OSS geometry checkpoint 恢复：候选 job 几何成功且 stage API 已登记 checkpoint、训练未完时中断该 staging Worker，等 lease 过期重新排队，以 `vggt` 开关启动，验 attempt 增加、已恢复几何未从头做、仍发布 `fast-colmap-sparse-v1`；另一次受控取消必须 `CANCELLED` 且无 reconstruction。`workerctl smoke` 正常不等于 ready。
4. 生产变更前做备份和读数：公网按运维手册 §4.3 的 `pg_dump -U rescene -Fc rescene` 和 `before-images.txt` 命令，`sha256sum "$dump"`、`pg_restore --list`，用同一 PostgreSQL 镜像 ID 的临时 `--network none` 容器实际恢复（`pg_restore --exit-on-error --no-owner -U rescene -d rescene`），校验 `alembic_version` 及关键表可读，不向生产回灌；保留原镜像和旧根、配置、完整 source/runtime SHA。通过 `docker exec -i rescene-db psql -XAt -v ON_ERROR_STOP=1 -U rescene -d rescene < infra/deploy/health_snapshot.sql`（把受审阅脚本通过 stdin 发送到生产主机）记录活动/排队/最近 Worker 心跳；同时保存 `health/ready`、工作台响应和镜像 ID。控制机内存低于 2 GiB、备份不可恢复、现网健康异常或源/运行身份有偏差，停止。
5. 生产 pilot：对旧 Worker `./workerctl drain`，最多等 60 分钟，要求 SQL `active=0`、Compute PID 无归属冲突且 GPU 锁可获取；再 `./workerctl stop` 并核对旧 PID/锁释放。用受控账号和公开冻结图片/视频各提交一个 FAST，取真实新 job ID，`NEXT/worker.env` 以 0600 原子替换设置 `RESCENE_FAST_GEOMETRY_ROLLOUT=canary:<image-job>,<video-job>`，用 NEXT 的 `./workerctl start`，确认 `status` 为 `running ... drain=no`，读取生产 `/v1/workers/status` 与 SQL 心跳。全局租约依旧按既有顺序，pilot 只改变名单任务的后端，非名单继续 VGGT，不修改优先级/抢占；pilot 最长 2 小时。两单都必须 `SUCCEEDED`、OSS 验证通过，已发布 metrics `geometry_route=fast-colmap-sparse-v1`、`degraded=null`、`photometric_step=6999`、`validation_registration_rate=1.0`；浏览器实际打开 SPZ，不只探测 URL；若有正常生产 FAST 落在 pilot 内，用其 metrics 核对 `fast-vggt-v1`（没有则补一条同 fixture 的非名单对照）。记录 job/reconstruction IDs、镜像 ID、Worker 源 SHA、路由、实际设备与观测时间。
6. pilot 全过后同样 drain→确认空闲→stop，仅把 NEXT 的受保护环境设为 `RESCENE_FAST_GEOMETRY_ROLLOUT=colmap` 并 start。再提交同类公开图、视频各一单，检查路由、恢复状态、健康、OSS 哈希与 Viewer；BALANCED/QUALITY 通过 staging 基线和定向回归确认没变（线上不重跑大任务）。观察激活后 24 小时或前 20 个 FAST 终态任务（先到者为准），保存已观察数量、成功/取消/失败、队龄与 worker 心跳；少量真实业务样本照实记录。两单业务探针成功、没有新增可归因于路线的失败、主动探针健康且队列无新增阻塞，才记 `deployed`。无权限/未执行/回滚/仍观察中分别记录，不写成上线验收成功。
7. 任何激活后非预期净失败、OOM/降级、错误路由、校验/Viewer 失败、连续两次（间隔 30 秒）API readiness 或 worker 心跳异常、或队列有待领任务且最老项连续 10 分钟比切换前基线多等 15 分钟，立刻 drain 暂停扩大暴露。已活跃用户任务正常收尾；只允许取消本次专用 test job，不能杀客户任务/外部进程。以原顺序 stop 并把 NEXT 改回 `vggt` 后 restart，这个回滚保留新 Worker 对两个 checkpoint 路由的识别；只有确认无 `QUEUED`/`LEASED`/`RUNNING` 且带候选 resume 证据的任务、并定位为新 Worker 代码本身故障时，才用旧根旧配置 `./workerctl start`。候选 checkpoint 或活动任务不能在 60 分钟内安全退出，则保持 drain、停扩大流量并报告 `recovery_unconfirmed`；不强停，不盲目重跑，不动数据库或公网镜像。恢复后提交一条 FAST 公开图验收 VGGT，确认旧服务镜像/迁移、租约及下载仍好，记录 `rolled_back`（命令失败仍非零）。SSH 中断先读取事务记录、PID、实际 env 模式及租约/锁，不重放变更。

## Critical files & anchors

- `src/rescene/job.py::run_job_spec` — 受保护的开关与恢复顺序只能在覆盖配置前决定。
- `src/rescene/pipeline.py::run_pipeline` — FAST 无点的旧 VGGT 专属回退不能作用于 COLMAP。
- `scripts/route_experiments_v3.py::trial_config/main` — 冻结 hash、步骤、无降级、SPZ 校验。
- `scripts/evaluate_large_study.py::source_map/evaluate` — 参考源映射与官方 2 cm 分数，不可使用 proxy 晋级。
- `scripts/workerctl` — ROOT/DATA、锁/PID、drain/stop/start 与生产卡检查。

## Verification

1. 从仓库根（Python 3.11 ReScene 环境，Windows `.venv/Scripts/python.exe`，Linux `.venv/bin/python`）执行 `python -m pytest -q tests/test_job.py tests/test_pipeline.py tests/test_worker.py tests/test_metrics.py tests/test_offline_experiments.py tests/test_evaluation.py tests/test_dual_gpu_route_study.py`，仅适用此变更的测试。测试至少证明：FAST 精确名单走 sparse COLMAP，非名单/恶意 job JSON backend 仍走 VGGT，错误 rollout 环境 Worker 不领租约；切换后旧 `config.json` 保留 VGGT，回退开关后候选 `config.json` 保留 COLMAP，缺损 resume 不开始几何；COLMAP 无点不调用 VGGT；候选投产证据写实且 legacy 指标结果不受影响。实验测试使用最小合成结果记录：差 1 个验证视图、缺 GPU 采样、缺官方 F1、跨设备/环境不匹配或计时非有限必须拒绝；健康参考和无降级候选在同 fixture 满足全部门限可通过；失效 FAST 只有同机健康 BALANCED 参考才可能过，纯缺结果不进入 fallback。用 `tests/test_evaluation.py` 的 Sim(3) 测试样式对照实际映射核验。
   同一轮也运行 `python -m pytest -q tests/test_release_artifacts.py`；预期真实 manifest 中的路由不符时校验非零，未传路由选项仍能验证旧产物。
2. 在各主机从 staging 根执行下列模式；`ROOT` 为审阅提交解包根、`WORK` 为新批次、`HOST_DATA` 为该主机原研究运行时/数据根、`LOCK` 为 §4 指定锁、`DEADLINE` 为统一绝对 epoch，`WAVE` 是规划程序返回的本波路径：

   ```bash
   cd "$ROOT"
   export RESCENE_ROOT="$ROOT" RESCENE_EXPERIMENT_SOURCE="$ROOT" RESCENE_DATA_ROOT="$HOST_DATA"
   export RESCENE_DELIVERY_ROOT="$WORK" RESCENE_ARCHIVE_LOCAL=1 RESCENE_EXPERIMENT_ARCHIVE="$WORK/archive"
   export PYTHONPATH="$ROOT/src"
   .venv/bin/python scripts/a100_large_study.py --write-environment-lock
   .venv/bin/python scripts/dual_gpu_route_study.py --work-root "$WORK" --fixtures "$WORK/fixtures.json" --stage screen --action plan
   .venv/bin/python scripts/route_experiments_v3.py "$SPEC" --preflight
   flock --close -w 60 "$LOCK" .venv/bin/python -u scripts/supervise_route_experiments.py "$WAVE" --locked --deadline-epoch "$DEADLINE"
   # A100 only, for each usable 7k run, before gate:
   .venv/bin/python scripts/evaluate_large_study.py --run "$RUN" --scene "$SCENE" --reference "$ETH3D/reference" --frozen-root "$ETH3D/ready" --evaluator "$ROOT/third_party/multi-view-evaluation/build/ETH3DMultiViewEvaluation" --threshold 0.02
   .venv/bin/python scripts/dual_gpu_route_study.py --work-root "$WORK" --fixtures "$WORK/fixtures.json" --stage screen --action gate
   ```

   `SPEC` 对每个本波规格逐个执行，比较同组的预检输出；需要下一波时重复 `plan`→preflight→supervisor，不能重置 `DEADLINE`。`confirm` 仅在收齐两机 screen gate 成功之后替换 `screen` 同样执行。两机结果只合并通过/失败状态，不合并绝对数据。缺产物的格也要在门禁表列 `blocked` 或 `failed`。
3. 受控真实任务提交：在 5090 候选根使用 `RESCENE_API_URL="$TARGET_API" RESCENE_GOLDEN_PROFILES=fast RESCENE_GOLDEN_IMAGES="$IMAGE_DIR" RESCENE_GOLDEN_STATE="$RECEIPT" .venv/bin/python scripts/submit_production_golden.py --token-stdin < "$BEARER_FILE"`；视频以 `RESCENE_GOLDEN_VIDEO="$VIDEO"` 代替图片参数，使用不同收据、新项目（不指定 `RESCENE_GOLDEN_PROJECT_ID`），从收据取 `project_id` 与 `jobs.fast`。`BEARER_FILE` 为受保护账号会话文件；stdin 方式避免工具删 Token 文件。写操作结果不明先查 `/v1/projects/{project_id}/jobs`，不盲重发；用授权请求 `/v1/jobs/{job_id}`、`/v1/jobs/{job_id}/stages` 记录状态。

   ```bash
   curl -fsS "$TARGET_API/health/live"
   curl -fsS "$TARGET_API/health/ready"
   .venv/bin/python scripts/verify_release_artifacts.py --api-url "$TARGET_API" --token-file "$BEARER_FILE" --project-id "$PROJECT_ID" --expect-geometry-route "$EXPECTED_ROUTE" "$JOB_ID"
   ```

   验证必须为真实 API/OSS、job 成功、文件 SHA/尺寸和 manifest 一致；`EXPECTED_ROUTE` 随对照为 `fast-vggt-v1`，随候选为 `fast-colmap-sparse-v1`。旧 Worker（无标签）的硬回滚探针省略该开关，操作日志核实实际 VGGT 命令。生产 `TARGET_API=https://api.rescene.xyz`、工作台 `https://app.rescene.xyz/`；实际浏览器打开重建、确认模型可见及 SPZ/PLY 可下载。按 `未运行／本轮实测／历史／模拟` 分开出具证据。

## Assumptions & contingencies

- 本次将“算法路线替换”具体限定为生产 FAST 的几何后端，而不是分布式模型训练或改 BALANCED/QUALITY。默认只有证据完整才激活；研发失败仍交付失败账本和无线上变更的结论。
- 研究主机、生产 5090、隔离真实 OSS/API 与凭据的当前可达性尚未验证，执行前确认；缺一个必需条件执行可达工作并把切换记 `blocked`，绝不拿真实客户素材、错误租约环境或模拟平台冒充通过。


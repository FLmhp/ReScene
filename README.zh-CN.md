<p align="center">
  <img src="apps/site/public/media/rescene-mark.svg" width="96" height="96" alt="ReScene">
</p>

<h1 align="center">ReScene</h1>

<p align="center">把照片与视频，变成可浏览、可导出、可分享的 3D Gaussian Splatting 场景。</p>

<p align="center">
  <a href="README.md" hreflang="en" lang="en">English</a> ·
  <span lang="zh-CN">简体中文</span>
</p>

<p align="center">
  <a href="https://github.com/FLmhp/ReScene/actions/workflows/check.yml"><img src="https://github.com/FLmhp/ReScene/actions/workflows/check.yml/badge.svg" alt="check.yml 工作流状态"></a>
  <a href="https://github.com/FLmhp/ReScene/releases"><img src="https://img.shields.io/github/v/release/FLmhp/ReScene" alt="最新发布"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="许可：MIT"></a>
</p>

<p align="center">
  <a href="https://rescene.xyz/">项目官网</a> ·
  <a href="https://app.rescene.xyz/">在线工作台</a> ·
  <a href="https://github.com/FLmhp/ReScene/releases">下载</a>
</p>

## 概览与适用场景

ReScene 在一个仓库里包含完整的重建闭环：工作台（Web、Tauri 桌面、Expo Android、Taro 微信小程序）、FastAPI 控制面与 PostgreSQL 租约队列、把素材和产物存放在私有 OSS 的 GPU Worker，以及运行 VGGT、COLMAP 和 gsplat 的 Python 引擎。

当你围绕一个静态场景或物体拍摄一组有重叠的照片、或一段连续视频，并希望得到可浏览、可下载、可转交他人的 splat，而不是自行拼装几何流水线、任务队列、项目权限和签名产物交付时，它适合你。

它不是测量或 CAD 工具；这里不对吞吐或重建精度作任何承诺，结果取决于拍摄、路线与硬件。

## 为什么选 ReScene

工作台把通常分散在多个工具里的步骤串在一起。下面每一步都对应 `src/rescene_api` 与 `src/rescene_worker` 中已实现的路由：

1. **上传。** 照片或视频通过上传会话从客户端直传私有 OSS（`/v1/projects/{project_id}/assets/upload-session`，随后 `/v1/assets/{asset_id}/complete`），素材不经过 API 服务器中转。
2. **排队。** 选定路线创建任务（`POST /v1/projects/{project_id}/jobs`）后进入 PostgreSQL 租约队列；GPU Worker 领取任务、发送心跳，并上报各阶段进度与日志。
3. **跟踪与恢复。** 可读取任务状态、阶段历史与日志（`/v1/jobs/{job_id}`、`/v1/jobs/{job_id}/stages`、`/v1/jobs/{job_id}/logs`）；任务可取消或重试，Worker 断联后从已记录阶段继续。
4. **查看。** Viewer 在浏览器中用 WebGL 渲染 PLY 与 SPZ。
5. **交付。** 重建清单（`/v1/reconstructions/{reconstruction_id}/manifest`）返回各产物的签名 URL、大小与 SHA-256，其中包括 SPZ 和 PLY 场景文件。
6. **分享。** 分享（`POST /v1/reconstructions/{reconstruction_id}/shares`）是带有效期的令牌；撤销（`DELETE /v1/shares/{share_id}`）前，公开链接及其二维码可访问。

在 Web、桌面、Android 和微信小程序的素材区，可以用「编辑后上传图片」批量旋转 JPG 或 PNG、限制最长边或转换格式。先在本机预览，再把处理结果作为新素材上传，不修改原文件。普通图片和视频上传入口仍可使用。

与它所依赖的工具相比，优势在于工作流整合，而不是速度或质量：

| | 覆盖范围 | 仍需自行搭建 |
|---|---|---|
| [COLMAP](https://colmap.github.io/) | 运动恢复结构（SfM）与多视图立体（MVS），自带 GUI 和 CLI | 排队、项目状态、权限、查看器、交付与分享 |
| [Nerfstudio Splatfacto](https://docs.nerf.studio/nerfology/methods/splat.html) | Gaussian Splatting 训练、查看器与 PLY 导出 | 团队化使用：账号、项目状态、GPU 任务队列、签名交付、可撤销链接 |
| ReScene | 在 VGGT、COLMAP 与 gsplat 之上，把选线、排队、项目状态、查看器、SPZ/PLY 交付与可撤销分享放进同一工作流 | OSS、CUDA GPU 与自有模型权重 |

COLMAP 和 Splatfacto 都是自带查看器与导出能力的成熟引擎；ReScene 封装这些引擎，不声称在质量上超过它们。

## 路线和客户端

路线定义来自 `src/rescene/config.py::PROFILES`：

| 路线 | 几何 | 场景优化步数 | 最大输入帧数 | 说明 |
|---|---|---:|---:|---|
| `FAST` | VGGT | 7,000 | 80 | 不做 Bundle Adjustment |
| `BALANCED`（默认） | VGGT + Bundle Adjustment | 20,000 | 80 | 不做稠密重建 |
| `QUALITY` | COLMAP SfM / BA / MVS | 20,000 | 250 | 包含 COLMAP 稠密重建 |

步数是每个场景的 Gaussian 优化步数，不是重新训练 VGGT：VGGT 只做预训练权重推理。

| 客户端 | 正式发行 | 当前设备验证 |
|---|---|---|
| Web 工作台 | <https://app.rescene.xyz/> | 2026-12-13 观察入口返回 200；本轮未做新的 v1.1.0 浏览器流程验收 |
| Windows | [最新版](https://github.com/FLmhp/ReScene/releases/latest)中的 EXE 安装包；未做代码签名 | v1.0.0 曾在 Windows 11 安装并完成流程；v1.1.0 未在本轮安装 |
| Linux | [最新版](https://github.com/FLmhp/ReScene/releases/latest)中的 DEB 和 AppImage | 本版未在设备上验证 |
| macOS | [最新版](https://github.com/FLmhp/ReScene/releases/latest)中的 DMG；未签名、未公证 | 本版未在设备上验证 |
| Android | [最新版](https://github.com/FLmhp/ReScene/releases/latest)中的 APK；使用发布签名；不通过应用商店分发 | v1.0.0 已验证平板流程；v1.1.0 APK 未在真机安装 |
| 微信小程序 | 有历史体验版 | 当前体验版版本及真机验收未确认 |

Web 工作台、Tauri 桌面、Android 和微信小程序在首次启动的等待期间可播放一次 RS Logo 扫描。应用就绪后立即切换；减少动态效果时显示静态 Logo。独立官网、独立 Viewer、分享页和原命令行不播放开场动效。

任务详情会显示 API 实际记录的本轮开始时间和结束时间；重试会清除这两项，本次变更前创建的任务可能都不显示。

项目协作采用邀请制：邀请方签发一枚绑定受邀邮箱的一次性领取码，再自行转交给对方。ReScene 不发送邀请邮件。

「设置」分为账户与安全、通知偏好、外观、协议与许可。旧账户无需补填用户名，可继续用邮箱登录；设置用户名后，也可用用户名和密码登录，邮箱验证码仍使用邮箱。账户资料与订阅跨设备生效；外观只保存在当前设备并在确认会话后启用，未登录时跟随系统明暗、使用默认群青配色。

四端工作台的「快速操作」可打开已加载的项目，或前往「新建项目」「领取邀请」「项目列表」「通知」和「设置」，不会代为提交表单。Web 和桌面也可在非编辑区域按 `Ctrl+K` / `⌘+K` 打开。在「搜索设置」中输入「日志字号」，可直接定位到运行日志设置。

「外观」可预览跟随系统、浅色或深色，分别设置浅色和深色配色，并调整界面字号、布局密度和面板效果。自定颜色先更新预览，对比度符合要求后再应用。高级设置提供日志字号和字体、减少动态效果，以及恢复本设备默认外观。这些调整不会清空项目状态或上传队列。

站内公告和任务结果不依赖邮件。邮件默认关闭，在「通知偏好」验证账户邮箱后，可分别订阅重要公告和任务结果。管理员可以管理用户、发布或撤回公告、按筛选导出平台审计日志；在 Web 或桌面工作台复制公告只会填入一份新草稿，发布会生成新公告，原公告不会更改；有轮次记录的任务日志会显示对应轮次。应用内用户协议和隐私说明尚未生效，仓库及 Inter 字体许可可离线阅读。

Android 版会跟随实际窗口：手机保持两列，平板、折叠屏与分屏会为素材和项目增加列数；旋转设备不再重启应用，上传队列和填写中的表单不会因此丢失。应用还提供主屏小组件和长按快捷菜单，可直达「项目」「新建重建」和「通知」；二者只负责打开应用，不在应用外显示数量、项目名或链接，也不新增权限或网络访问，不支持长按菜单的旧桌面会忽略该入口。分享已完成的重建结果仍使用结果页的系统分享面板。

<p align="center">
  <img src="apps/site/public/media/viewer-reconstruction.webp" width="720" alt="ReScene Viewer 中重建完成的平屋顶建筑">
  <br>
  <sub>ReScene 用 <a href="apps/site/public/flat-roof.LICENSE.txt">Matthew Guertin 的 flat-roof 航拍影像（CC BY 4.0）</a>重建，截图来自 Web Viewer，并非实时重建或本轮基准测试结果。</sub>
</p>

## 本地开始

基础环境：Python 3.11、[uv](https://docs.astral.sh/uv/)、Node.js 22 与 pnpm 10.18.3。API 与 Web 工作台可在 CPU + SQLite 上本地运行；官网预览只需要 Node。

Windows PowerShell：

```powershell
py -3.11 -m venv .venv
uv pip install --python .venv/Scripts/python.exe -c infra/api/constraints.txt -e ".[dev,api,worker]" scipy
pnpm install --frozen-lockfile
```

Linux / macOS：

```bash
python3.11 -m venv .venv
uv pip install --python .venv/bin/python -c infra/api/constraints.txt -e '.[dev,api,worker]' scipy
pnpm install --frozen-lockfile
```

用本地 SQLite 启动 API（启动时自动执行迁移）：

```powershell
New-Item -ItemType Directory -Force .cache/dev | Out-Null
$env:RESCENE_DATABASE_URL = "sqlite:///.cache/dev/rescene.db"
$env:RESCENE_PUBLIC_WEB_URL = "http://localhost:3000"
.venv/Scripts/python.exe -m uvicorn rescene_api.main:app --host 127.0.0.1 --port 8000 --reload
```

Linux / macOS 改用 `mkdir -p .cache/dev`、`export RESCENE_DATABASE_URL=sqlite:///.cache/dev/rescene.db`、`export RESCENE_PUBLIC_WEB_URL=http://localhost:3000` 与 `.venv/bin/python -m uvicorn rescene_api.main:app --host 127.0.0.1 --port 8000 --reload`。

再另开终端：

```bash
pnpm --filter rescene-web dev   # 工作台 http://localhost:3000
pnpm --filter @rescene/site dev # 静态官网 http://127.0.0.1:4320
```

真实上传需要配置 OSS/RAM，真实重建还需要带模型权重的 CUDA GPU Worker；Worker 离线时任务继续排队。开发默认密钥仅限本机回环使用。桌面原生、Android、小程序与发布命令见 [CONTRIBUTING.md](CONTRIBUTING.md)。

1.0.0 起部署模板默认开启并行：`worker.env.example` 设为 2 个任务槽位、2 个 GPU 阶段槽位和 28000 MiB 显存预留预算，`infra/compose.yaml` 允许 API 为每个 Worker 发放 2 个租约。两段几何不会同时运行，一个任务的几何可以与另一任务的训练重叠。代码默认仍为 1 个槽位，未设置这些变量的部署仍一次领取一个任务。适用范围与回退见 [部署与运维](docs/单5090系统部署与运维.md) 和 [5090 验证](docs/v0.8.3-验收测试报告.md)。

### 交互式终端

`rescene` 直接在本机 `data/`、`runs/` 上运行引擎，不经过账号与 API；`rescene-tui` 是同一组命令的交互界面；`scripts/rescene-node` 通过 SSH 管理 GPU 节点。三者从源码安装，不在 Release 附件中，详见 [用户手册](docs/用户手册.md) §12。

```bash
python -m pip install -e ".[tui]"
rescene-tui
```

输入 `/` 按命令名称或说明筛选，输入参数后不再显示建议。`Tab` 补全；用 `↑`/`↓` 明确选择建议后，按 `Enter` 只填入，不执行。直接输入 `/help` 等完整命令时，按 `Enter` 即可执行。菜单关闭时，`↑`/`↓` 可回看本次会话最近 100 条命令。`Esc` 关闭建议并保留草稿，或取消正在运行的命令。`PgUp`/`PgDn` 滚动转录，`Ctrl+End` 回到最新输出。空闲时用 `/quit` 退出，没有命令运行时按 `Ctrl+Q` 退出；命令运行中需先按 `Esc` 取消。

脚本、输出重定向和自动化继续使用原有的 `rescene`。取消命令不会删除已有产物。

## 文档与许可

| 我想…… | 入口 |
|---|---|
| 使用工作台、查看场景、管理账号 | [用户手册](docs/用户手册.md) |
| 理解 API、数据模型与各端实现 | [项目说明](docs/项目说明.md) |
| 修改代码、提交 PR、验证或发布 | [开发与发布指南](CONTRIBUTING.md) |
| 部署、升级、备份或回滚 | [部署与运维](docs/单5090系统部署与运维.md) |
| 核对当前发布的内容 | [更新记录](CHANGELOG.md) |
| 核对当前版本的验收依据 | [v1.1.0 验收测试报告](docs/v1.1.0-验收测试报告.md) |

具体构建的部署验收细节写在对应版本的发布说明与验收报告里，不写进本文件。

项目自有源代码与文档采用 [MIT 许可](LICENSE)，版权 © 2026 ReScene contributors。该许可不覆盖项目运行时可能涉及的全部内容：

- **VGGT-1B 权重** — [facebook/VGGT-1B](https://huggingface.co/facebook/VGGT-1B) 为 CC BY-NC 4.0（非商用）。运行 FAST 与 BALANCED 路线不代表获得这些权重的商用权利。
- **Inter 字体** — SIL Open Font License 1.1，见 [Inter-LICENSE.txt](packages/design-tokens/assets/Inter-LICENSE.txt)。
- **Flat-roof 建筑** — ReScene 的 SPZ 演示产物由 Matthew Guertin 的 Drone Building Scans（CC BY 4.0）中 `flat-roof` 场景裁剪并转换而来。官网首屏点击后加载，`/demo/` 可直接打开。见[署名与处理说明](apps/site/public/flat-roof.LICENSE.txt)。
- **ETH3D 数据** — 实验中所用数据受 ETH3D 数据集条款约束，见 <https://www.eth3d.net/>。
- **plyfile** — [GPLv3](https://pypi.org/project/plyfile/)，Python 引擎的运行时依赖。

容器镜像、模型权重、数据集以及完整依赖组合不按 MIT 重新授权；再分发或商业使用前请逐个核对各组件的自身条款。

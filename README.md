<p align="center">
  <img src="apps/site/public/media/rescene-mark.svg" width="96" height="96" alt="ReScene">
</p>

<h1 align="center">ReScene</h1>

<p align="center">Turn photos and videos into 3D Gaussian splat scenes you can inspect, export and share.</p>

<p align="center">
  English ·
  <a href="README.zh-CN.md" hreflang="zh-CN" lang="zh-CN">简体中文</a>
</p>

<p align="center">
  <a href="https://github.com/FLmhp/ReScene/actions/workflows/check.yml"><img src="https://github.com/FLmhp/ReScene/actions/workflows/check.yml/badge.svg" alt="check.yml workflow status"></a>
  <a href="https://github.com/FLmhp/ReScene/releases"><img src="https://img.shields.io/github/v/release/FLmhp/ReScene" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
</p>

<p align="center">
  <a href="https://rescene.xyz/">Website</a> ·
  <a href="https://app.rescene.xyz/">Workbench</a> ·
  <a href="https://github.com/FLmhp/ReScene/releases">Downloads</a>
</p>

## Overview & when to use

ReScene is one repository for the whole reconstruction loop: a workbench (Web, Tauri desktop, Expo Android, Taro WeChat mini program), a FastAPI control plane with a PostgreSQL lease queue, a GPU worker that stores inputs and artifacts in private OSS, and a Python engine that runs VGGT, COLMAP and gsplat.

Reach for it when you can shoot a set of overlapping photos or one continuous video around a static scene or object, and you want a splat you can browse, download and hand to someone else — without assembling a geometry pipeline, a job queue, project permissions and signed artifact delivery yourself.

It is not a metrology or CAD tool, and nothing here is a promise about throughput or reconstruction accuracy. Results depend on capture, route and hardware.

## Why ReScene

The workbench joins the steps that are otherwise separate tools. Every step below is served by routes in `src/rescene_api` and `src/rescene_worker`:

1. **Upload.** Photos or a video go straight from the client to private OSS through an upload session (`/v1/projects/{project_id}/assets/upload-session`, then `/v1/assets/{asset_id}/complete`); media never transits the API server.
2. **Queue.** Creating a job with a route (`POST /v1/projects/{project_id}/jobs`) puts it in a PostgreSQL lease queue. A GPU worker claims it, heartbeats, and reports per-stage progress and logs.
3. **Watch and recover.** Task status, stage history and logs are readable (`/v1/jobs/{job_id}`, `/v1/jobs/{job_id}/stages`, `/v1/jobs/{job_id}/logs`); a job can be cancelled or retried, and the worker resumes from recorded stages after a disconnect.
4. **Inspect.** The Viewer renders PLY and SPZ in the browser with WebGL.
5. **Deliver.** The reconstruction manifest (`/v1/reconstructions/{reconstruction_id}/manifest`) returns signed URLs, sizes and SHA-256 values for each artifact, including the scene in SPZ and PLY.
6. **Share.** A share (`POST /v1/reconstructions/{reconstruction_id}/shares`) is a token with an expiry; the public link and its QR code work until the share is revoked (`DELETE /v1/shares/{share_id}`).

On Web, desktop, Android, and WeChat, use **Edit images before uploading** to rotate a batch of JPG or PNG files, limit their longest edge, or change their format. Preview the copies locally, then upload them as new materials. The originals are not modified, and ordinary image and video upload still works the same way.

Compared with the tools it builds on, the advantage is workflow integration, not speed or quality:

| | Scope | What you still wire yourself |
|---|---|---|
| [COLMAP](https://colmap.github.io/) | Structure-from-motion and multi-view stereo (SfM/MVS), with its own GUI and CLI | Queueing, project state, permissions, viewer, delivery and sharing |
| [Nerfstudio Splatfacto](https://docs.nerf.studio/nerfology/methods/splat.html) | Gaussian splat training, a viewer and PLY export | Serving that to a team: accounts, project state, GPU job queue, signed delivery, revocable links |
| ReScene | Route selection, queueing, project state, viewer, SPZ/PLY delivery and revocable shares in one workflow, on top of VGGT, COLMAP and gsplat | OSS, CUDA GPU capacity and its own model weights |

COLMAP and Splatfacto are mature engines with their own viewers and exporters; ReScene wraps established engines rather than claiming to beat them.

## Routes & clients

Routes come from `src/rescene/config.py::PROFILES`:

| Route | Geometry | Scene optimization steps | Max input frames | Notes |
|---|---|---:|---:|---|
| `FAST` | VGGT | 7,000 | 80 | No bundle adjustment |
| `BALANCED` (default) | VGGT + bundle adjustment | 20,000 | 80 | No dense reconstruction |
| `QUALITY` | COLMAP SfM / BA / MVS | 20,000 | 250 | Includes COLMAP dense reconstruction |

The step counts are per-scene Gaussian optimization steps, not retraining of VGGT: VGGT runs inference with pretrained weights.

| Client | Official release | Current device verification |
|---|---|---|
| Web workbench | <https://app.rescene.xyz/> | Public entry returned 200 at the 2026-12-13 observation; no new v1.1.0 browser run |
| Windows | Setup EXE in the [latest release](https://github.com/FLmhp/ReScene/releases/latest); not code-signed | v1.0.0 was installed and used on Windows 11; v1.1.0 was not installed in this round |
| Linux | DEB and AppImage in the [latest release](https://github.com/FLmhp/ReScene/releases/latest) | Not verified on a device for this version |
| macOS | DMG in the [latest release](https://github.com/FLmhp/ReScene/releases/latest); not signed or notarized | Not verified on a device for this version |
| Android | APK in the [latest release](https://github.com/FLmhp/ReScene/releases/latest); release-signed; not distributed through an app store | v1.0.0 tablet flow was verified; the v1.1.0 APK was not installed on a device |
| WeChat mini program | Historical trial version exists | The current trial version and real-device acceptance are unconfirmed |

The Web workbench, Tauri desktop app, Android app, and WeChat mini program can show a single RS logo scan while starting. The screen gives way as soon as the app is ready and stays static with reduced motion. The separate website, standalone Viewer and share pages, and plain CLI do not use this opening animation.

Task details show the current attempt's start and finish times when the API recorded them. Retrying a job clears both times; jobs created before this change can show neither.

Project collaboration is by invitation: the inviter issues a one-time claim code bound to an invited email address and forwards the code to that person by hand. ReScene does not send invitation emails.

**Settings** separates account and security, notification preferences, device appearance, and legal texts. Existing accounts can keep signing in by email without choosing a username. A saved username also works with password sign-in; email-code flows still use an email address. Account changes and subscriptions apply across devices. Appearance is saved only on the device and applies after session verification; signed-out workbenches follow the system with the default ultramarine colorway.

**Quick Actions** opens a loaded project or takes you to New Project, Claim Invitation, Projects, Notifications, or Settings. It never submits a form. Open it from the workbench on all four clients, or press `Ctrl+K` / `⌘+K` from a non-editing area on Web and desktop. In **Search settings**, try “日志字号” to jump to the run log options.

Under **Appearance**, preview System, Light, or Dark, optionally set separate colors for Light and Dark, and adjust interface size, layout density, and panel style. Custom colors change the preview first; apply them only after the contrast check passes. Advanced settings control log size and font, reduced motion, and resetting this device’s appearance. These changes do not clear project state or upload queues.

In-app announcements and task results are independent of email. Email is off by default: verify the account email in **Notification Preferences**, then opt in to important announcements, task results, or both. Administrators can manage users, publish or withdraw announcements, and export filtered platform audit logs. Copying an announcement in the Web or desktop workbench only prefills a new draft: publishing it creates a separate announcement and leaves the original unchanged. Task run logs identify the attempt when available. The in-app agreement and privacy text are drafts, not in force; the repository and Inter licenses are available offline.

On Android the workbench follows its window: phones keep two columns, tablets, foldables and split-screen add columns for materials and projects, and rotating the device no longer restarts the app, so an upload queue or a half-filled form survives the change. The app also offers a home-screen widget and long-press shortcuts for **Projects**, **New reconstruction** and **Notifications**. They only open the app — no counts, project names or links are shown outside it, no permission or network access is added, and older launchers ignore the long-press menu. Sharing a finished result still goes through the system share sheet on the result screen.

<p align="center">
  <img src="apps/site/public/media/viewer-reconstruction.webp" width="720" alt="The reconstructed flat-roof building in the ReScene Viewer">
  <br>
  <sub>ReScene reconstruction from <a href="apps/site/public/flat-roof.LICENSE.txt">Matthew Guertin's flat-roof aerial imagery (CC BY 4.0)</a>, shown in the Web Viewer. Not a live reconstruction or a new benchmark.</sub>
</p>

## Get started

Prerequisites: Python 3.11, [uv](https://docs.astral.sh/uv/), Node.js 22 and pnpm 10.18.3. The API and Web workbench run locally on CPU with SQLite; the site preview needs only Node.

Windows PowerShell:

```powershell
py -3.11 -m venv .venv
uv pip install --python .venv/Scripts/python.exe -c infra/api/constraints.txt -e ".[dev,api,worker]" scipy
pnpm install --frozen-lockfile
```

Linux / macOS:

```bash
python3.11 -m venv .venv
uv pip install --python .venv/bin/python -c infra/api/constraints.txt -e '.[dev,api,worker]' scipy
pnpm install --frozen-lockfile
```

Start the API against a local SQLite database (migrations run at startup):

```powershell
New-Item -ItemType Directory -Force .cache/dev | Out-Null
$env:RESCENE_DATABASE_URL = "sqlite:///.cache/dev/rescene.db"
$env:RESCENE_PUBLIC_WEB_URL = "http://localhost:3000"
.venv/Scripts/python.exe -m uvicorn rescene_api.main:app --host 127.0.0.1 --port 8000 --reload
```

On Linux / macOS use `mkdir -p .cache/dev`, `export RESCENE_DATABASE_URL=sqlite:///.cache/dev/rescene.db`, `export RESCENE_PUBLIC_WEB_URL=http://localhost:3000` and `.venv/bin/python -m uvicorn rescene_api.main:app --host 127.0.0.1 --port 8000 --reload` instead.

Then, in another terminal:

```bash
pnpm --filter rescene-web dev   # workbench at http://localhost:3000
pnpm --filter @rescene/site dev # static site at http://127.0.0.1:4320
```

Real uploads need OSS/RAM configuration, and a real reconstruction needs a CUDA GPU Worker with model weights; queued tasks wait while the worker is offline. Development defaults are for local loopback only. Native desktop, Android, mini program and release commands are in [CONTRIBUTING.md](CONTRIBUTING.md).

Since 1.0.0 the deployment templates enable parallel work: `worker.env.example` sets two task slots, two GPU stage slots and a 28000 MiB VRAM reservation budget, and `infra/compose.yaml` lets the API grant two leases per worker. Two geometry stages never run at once; one task's geometry can overlap another's training. Code defaults stay at one slot, so deployments without these variables keep leasing one task at a time. See [deployment and operations](docs/单5090系统部署与运维.md) and [RTX 5090 validation](docs/v0.8.3-验收测试报告.md) for limits and rollback.

### Interactive terminal

`rescene` runs the engine directly on local `data/` and `runs/` without an account or the API; `rescene-tui` is an interactive front end for the same commands, and `scripts/rescene-node` manages GPU nodes over SSH. All three install from source and are not part of the release downloads; see the [user manual](docs/用户手册.md) §12.

```bash
python -m pip install -e ".[tui]"
rescene-tui
```

Type `/` to filter commands by name or description before entering arguments. `Tab` completes a suggestion; `↑`/`↓` select one, and `Enter` fills an explicitly selected suggestion without running it. `Enter` runs a completed command, including one typed directly like `/help`. When the menu is closed, `↑`/`↓` recall up to 100 commands from this session. `Esc` closes suggestions without clearing your draft, or cancels a running command. `PgUp`/`PgDn` scroll the transcript and `Ctrl+End` follows the latest output. Use `/quit` when idle, or `Ctrl+Q` to exit while no command is running; if a command is running, press `Esc` first to cancel it.

Use `rescene` as before for scripts, redirected output, and automation. Cancelling a command leaves existing outputs in place.

## Docs & license

| I want to… | Start here |
|---|---|
| Use the workbench, view a scene, manage an account | [User manual](docs/用户手册.md) |
| Understand the API, data model and clients | [Project notes](docs/项目说明.md) |
| Change code, open a PR, validate or release | [Contributing guide](CONTRIBUTING.md) |
| Deploy, upgrade, back up or roll back | [Deployment and operations](docs/单5090系统部署与运维.md) |
| Check what the current release contains | [CHANGELOG](CHANGELOG.md) |
| Check what the current release was verified against | [v1.1.0 acceptance report](docs/v1.1.0-验收测试报告.md) |

Deployment acceptance details for a given build live in its release notes and the linked acceptance report, not in this file.

The project's own source code and documentation are [MIT licensed](LICENSE), © 2026 ReScene contributors. That license does not extend to everything the project can run:

- **VGGT-1B weights** — [facebook/VGGT-1B](https://huggingface.co/facebook/VGGT-1B) is CC BY-NC 4.0 (non-commercial). Running the FAST and BALANCED routes does not grant commercial rights to those weights.
- **Inter font** — SIL Open Font License 1.1, see [Inter-LICENSE.txt](packages/design-tokens/assets/Inter-LICENSE.txt).
- **Flat-roof building** — ReScene's SPZ demo export is cropped and converted from the *flat-roof* scene in Matthew Guertin's Drone Building Scans (CC BY 4.0). The homepage loads it on click and `/demo/` opens it directly. See the [attribution and processing notes](apps/site/public/flat-roof.LICENSE.txt).
- **ETH3D data** — used in experiments under the ETH3D dataset terms at <https://www.eth3d.net/>.
- **plyfile** — [GPLv3](https://pypi.org/project/plyfile/), a runtime dependency of the Python engine.

Container images, model weights, datasets and the combined dependency set are not relicensed as MIT; check each component's own terms before redistributing or using ReScene commercially.

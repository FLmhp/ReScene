# ReScene 开发规范

## 项目入口

ReScene 使用 Python 引擎、FastAPI、PostgreSQL 租约队列和 OSS。客户端含 Web、Tauri 桌面、Expo Android 与 Taro 小程序；Web 与桌面复用 packages/workbench，契约在 packages/schemas，调用在 packages/api-client。

- Python 3.11、Node.js 22、pnpm 10.18.3，版本以锁文件为准；先读所在目录 AGENTS.md，Web 另见 apps/web/AGENTS.md。
- 符号与调用关系优先用 codebase-memory-mcp，错误文本、配置和图谱缺口用 rg。
- 用户指令优先，既有授权持续有效，常规可逆实现由开发者决定。

## 实现原则

- 改前核对调用方、数据格式与测试，复用共享包；按行为补测试，样式用视觉验证。
- API 变化依次同步服务端、共享 schema、API client 与四端；服务端校验资源权限，UI 禁用按钮只作反馈。
- 兼容历史素材、任务与安装版本；失败、重试、取消和并发一致。

## 界面规范

- 颜色取自 packages/design-tokens，支持跟随系统、浅色与深色；偏好按设备保存并保留至退出后，切换不重置上传队列与表单。
- 四端沿用相同信息层级与文案，平台组件适配各自交互。
- 关键操作带文字标签，焦点可见，文字对比度至少 4.5∶1；触控区至少 44 逻辑像素，适配安全区、大字体与软键盘。
- 异步操作提供加载、空、失败与重试；缩略图按需获取，签名链接限时。
- Viewer 画布保持深色，外围工具与状态反馈跟随主题。

## 验证

命令见 CONTRIBUTING.md。

| 修改范围 | 必要检查 |
|---|---|
| Python / API | Ruff、pytest、权限与失败路径 |
| 契约 / 共享包 | typecheck、受影响测试与构建 |
| Web / 桌面 | 宽窄屏、浅深主题、键盘与截图 |
| Android / 小程序 | 类型检查、平台构建与设备验证 |
| 发布 | 版本一致性、源码及产物 SHA-256、安装升级 |

报告注明提交、设备、数据来源与结果，模拟 API、历史结果和本轮实测分别标注；GPU 离线时用已有产物浏览，训练回归记为待验收。交付含实现、验证与文档，说明构建、上线、上传、安装状态、阻塞与待验收项。

## Git 与发布

- 从最新目标分支创建工作分支，名称必须是小写功能名（如 `ui-fix-display`、`worker-parallel`、`docs/acceptance`），允许 `/` 分段，不使用 `codex/` 前缀；不在 `main` 直接改，保留用户已有修改。
- 提交遵循 Conventional Commits：type 用 `scripts/check-commits.mjs` 的允许列表，scope 用其中的 `SCOPES` 白名单；`Merge ` 开头的合并提交豁免。
- 本地启用 `git config core.hooksPath .githooks`；提交前也可运行 `node scripts/check-commits.mjs --message-file <file>`、`--branch <name>` 或 `--range <range>`。CI 校验 PR 分支名和提交范围。
- 合并后删除已合入的本地与远端分支，GitHub 仓库保持 `delete_branch_on_merge=true`。
- VERSION 是版本事实源，用 scripts/bump-version.mjs 同步元数据与 versionCode。
- 发布前检查 CI，源码、标签与产物同属一个提交，安装包附 SHA-256。
- 部署前备份数据库与镜像，逐个升级并验证业务入口，失败回退对应镜像。
- 公网服务器有其他服务，变更限于 ReScene 目录、容器与站点。
- GPU 维护先查任务、锁与进程归属，实验用独立目录并保留结果。
- 凭据从受保护文件或 CI Secret 读取；Git、日志、截图与发布附件不得含密码、Token、私钥、keystore、模型或运行数据。

## 规则自迭代

- 先记录明确的复现或验收证据，再改规则。
- 只把反复出现或独立核验的跨任务经验合并为一条可执行规则；单次或平台问题写进测试或对应文档。
- 更新规则时同时合并过期条目并重新核验；规则不得扩大授权、开启常驻任务或跳过人工验收；用户可感知的契约改动同步两份 README。

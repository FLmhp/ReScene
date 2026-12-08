import icon from "../../assets/icon.png";
import { AssetThumbnail } from "../../asset-thumbnail";
import { BottomNav } from "../../bottom-nav";
import { Screen } from "../../screen";
import { StartupSplash, useLaunchStartup } from "../../startup";
import { explainError, ResceneApiError } from "@rescene/api-client";
import {
  PROJECT_FILTERS, PROJECT_PREFS_KEY, PROJECT_SORTS, PROJECT_VIEWS,
  arrangeProjects, collectionSummary, defaultDirection, formatDateTime, parseProjectPrefs, projectLibraryPage,
  projectState, QUICK_ACTION_COPY, quickActionMatches, type Project, type ProjectFilter,
  type ProjectSummary, type ProjectView, type QuickActionDestination, type User,
} from "@rescene/schemas";
import { Button, Image, Input, Label, Picker, Text, View } from "@tarojs/components";
import Taro, { useDidHide, useDidShow } from "@tarojs/taro";
import { useCallback, useEffect, useRef, useState } from "react";

import {
  apiBaseUrl, authenticate, authenticateWithCode, client, currentQueueOwner, hasToken, hasVerifiedSession,
  isQueueOwnerCurrent, onSessionExpired, queueClient, renewSession, resetPasswordWithCode,
  sendEmailCode, verifySession,
} from "../../api";
import { LEGACY_QUEUE_NOTICE, QUEUE_PAUSED, type QueueOwner } from "@rescene/uploader";
import { hasLegacyQueue, replayQueued } from "../../queue";
import { consumeLogoutNotice } from "../../navigation";
import { useCollectionPrefs } from "../../collection-prefs";

// api.ts relaunches this page when a credential expires, so the notice must
// survive that remount to stay actionable.
const EXPIRY_NOTICE_KEY = "rescene-session-expired";
const EXPIRED_NOTICE = "登录已过期，请重新登录。";
const EMAIL_PATTERN = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const CODE_PATTERN = /^\d{6}$/;
type AuthMode = "login" | "code" | "reset" | "register";
const AUTH_TITLES: Record<AuthMode, string> = {
  login: "登录",
  code: "验证码登录",
  reset: "重置密码",
  register: "创建账号",
};
const AUTH_DESCRIPTIONS: Record<AuthMode, string> = {
  login: "登录后可查看项目和重建结果。",
  code: "使用邮箱收到的 6 位验证码登录。",
  reset: "验证邮箱后设置新密码。",
  register: "此邮箱用于登录和找回密码。",
};
type CodePurpose = "login" | "reset";
type CodeFeedback = { purpose: CodePurpose; address: string; tone: "status" | "error"; text: string };
const ROLE_LABEL: Record<Project["effective_role"], string> = {
  owner: "所有者",
  admin: "管理员",
  member: "成员",
  viewer: "只读",
};
const PROJECT_STATE_LABEL: Record<Exclude<ProjectFilter, "all">, string> = {
  running: "重建中",
  done: "已完成",
  failed: "失败",
  idle: "未开始",
};
const PROJECT_STATE_TONE: Record<Exclude<ProjectFilter, "all">, string> = {
  running: "status-running",
  done: "status-succeeded",
  failed: "status-failed",
  idle: "",
};

function normalizeEmail(value: string): string {
  return value.trim().toLowerCase();
}

function codePurpose(mode: AuthMode): CodePurpose {
  return mode === "reset" ? "reset" : "login";
}

function serverLabel(): string {
  if (!apiBaseUrl) return "未配置（请设置 TARO_APP_API_URL）";
  if (!apiBaseUrl.startsWith("https://")) return `${apiBaseUrl}（非 HTTPS，微信真机无法访问）`;
  return apiBaseUrl;
}

function message(reason: unknown, fallback: string): string {
  if (reason instanceof ResceneApiError) {
    if (reason.status === 401) return "登录已过期，请重新登录。";
    if (reason.status === 403) return "没有权限执行此操作。";
    if (reason.status === 422) return reason.detail || "输入无效，请检查后重试。";
    return explainError(reason, reason.detail || fallback);
  }
  return reason instanceof Error ? reason.message : fallback;
}

function codeError(reason: unknown, fallback: string): string {
  if (reason instanceof ResceneApiError) {
    if (reason.status === 401) return "验证码无效或已过期，请重新获取。";
    if (reason.status === 429) return "操作过于频繁，请稍后再试。";
  }
  return message(reason, fallback);
}

function openProject(project: ProjectSummary, owner: QueueOwner | null, onError: () => void, onStale: () => void) {
  if (!owner || !hasVerifiedSession() || !isQueueOwnerCurrent(owner)) { onStale(); return; }
  void Taro.navigateTo({ url: `/pages/project/index?id=${encodeURIComponent(project.id)}&name=${encodeURIComponent(project.name)}`, fail: onError });
}

function ProjectStatus({ project }: { project: ProjectSummary }) {
  const state = projectState(project);
  const tone = PROJECT_STATE_TONE[state];
  return <Text className={`status-chip${tone ? ` ${tone}` : ""}`}>{PROJECT_STATE_LABEL[state]}</Text>;
}

function ProjectTile({ project, view, owner, onError, onStale }: {
  project: ProjectSummary;
  view: ProjectView;
  owner: QueueOwner | null;
  onError: () => void;
  onStale: () => void;
}) {
  const open = () => openProject(project, owner, onError, onStale);
  const updated = formatDateTime(project.latest_job?.updated_at ?? project.created_at);
  if (view === "compact") {
    return <View className="project-row project-row-compact" role="button" hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} onClick={open}>
      <Text className="label project-row-name">{project.name}</Text>
      <View className="project-row-end"><ProjectStatus project={project} /><Text className="project-chevron" aria-hidden>›</Text></View>
    </View>;
  }
  if (view === "tiles") {
    return <View className="project-card" role="button" hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} onClick={open}>
      <View className="project-card-cover">{project.cover ? <AssetThumbnail asset={project.cover} /> : <View className="preview-image preview-placeholder"><Text>项目</Text></View>}</View>
      <View className="project-card-body">
        <Text className="label project-row-name">{project.name}</Text>
        <ProjectStatus project={project} />
        <Text className="muted">{project.asset_count} 个素材 · 更新 {updated}</Text>
      </View>
    </View>;
  }
  if (view === "detail") {
    return <View className="project-row project-row-detail" role="button" hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} onClick={open}>
      {project.cover ? <View className="project-cover"><AssetThumbnail asset={project.cover} /></View> : <View className="project-cover preview-placeholder"><Text>项目</Text></View>}
      <View className="project-tile-body">
        <View className="project-row-title"><Text className="label">{project.name}</Text><ProjectStatus project={project} /></View>
        <Text className="muted">{project.asset_count} 个素材 · {project.job_count} 个任务 · {ROLE_LABEL[project.effective_role]}</Text>
        <Text className="muted">更新 {updated} · 创建 {formatDateTime(project.created_at)}</Text>
      </View>
    </View>;
  }
  return <View className="project-tile" role="button" hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} onClick={open}>
    {project.cover ? <View className="project-cover"><AssetThumbnail asset={project.cover} /></View> : <View className="project-cover preview-placeholder"><Text>项目</Text></View>}
    <View className="project-tile-body">
      <Text className="label">{project.name}</Text>
      <View className="project-tile-meta">
        <ProjectStatus project={project} />
        <Text>{`${project.asset_count} 个素材 · 更新 ${updated}`}</Text>
      </View>
    </View>
    <Text className="project-chevron" aria-hidden>›</Text>
  </View>;
}

export default function IndexPage() {
  const [projectPage, setProjectPage] = useState(0);
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirm, setShowConfirm] = useState(false);
  const [user, setUser] = useState<User | null>(null);
  const [recovering, setRecovering] = useState(hasToken());
  const startup = useLaunchStartup(recovering);
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectsLoading, setProjectsLoading] = useState(false);
  const [projectsFailed, setProjectsFailed] = useState(false);
  const [search, setSearch] = useState("");
  const [email, setEmail] = useState("");
  const [identifier, setIdentifier] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [code, setCode] = useState("");
  const [mode, setMode] = useState<AuthMode>("login");
  const [codeCooldown, setCodeCooldown] = useState(0);
  const [codePending, setCodePending] = useState(false);
  const [codeFeedback, setCodeFeedback] = useState<CodeFeedback | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [legacyQueue] = useState(hasLegacyQueue);
  const [busy, setBusy] = useState(false);
  const [unread, setUnread] = useState(0);
  const [quickOpen, setQuickOpen] = useState(false);
  const [quickQuery, setQuickQuery] = useState("");
  const [projectSearchFocus, setProjectSearchFocus] = useState(false);
  const [projectFilter, setProjectFilter] = useState<ProjectFilter>("all");
  const [projectPrefs, updateProjectPrefs] = useCollectionPrefs(PROJECT_PREFS_KEY, parseProjectPrefs);
  const ownerKey = user?.id ?? "";
  const authLock = useRef(false);
  const recoveryLock = useRef(false);
  const booted = useRef(false);
  const codeRequest = useRef(0);
  const codePendingRef = useRef(false);
  const cooldownUntil = useRef(0);
  const emailRef = useRef("");
  const emailEditVersion = useRef(0);
  const modeRef = useRef<AuthMode>("login");
  // Projects belong to the exact queue owner that loaded them; a stale owner
  // or generation is hidden even before state cleanup finishes.
  const projectsOwner = useRef<QueueOwner | null>(null);
  const projectRequest = useRef(0);

  useEffect(() => {
    if (codeCooldown <= 0) return;
    const timer = setTimeout(() => setCodeCooldown((seconds) => Math.max(0, seconds - 1)), 1000);
    return () => clearTimeout(timer);
  }, [codeCooldown]);

  // Quick actions belong to one verified identity; a new account or an
  // anonymous fallback must not expose the previous project list.
  useEffect(() => {
    setQuickOpen(false);
    setQuickQuery("");
    setProjectSearchFocus(false);
    if (!ownerKey) {
      projectsOwner.current = null;
      setProjectsLoading(false);
      setProjectsFailed(false);
    }
  }, [ownerKey]);

  useEffect(() => {
    try {
      if (Taro.getStorageSync<string>(EXPIRY_NOTICE_KEY)) {
        Taro.removeStorageSync(EXPIRY_NOTICE_KEY);
        setError(EXPIRED_NOTICE);
      }
    } catch { /* The login form is available even when local storage fails. */ }
    return onSessionExpired(() => {
      setUser(null);
      projectsOwner.current = null;
      setProjects([]);
      setProjectsLoading(false);
      setProjectsFailed(false);
      setQuickOpen(false);
      setQuickQuery("");
      setProjectSearchFocus(false);
      setUnread(0);
      setSearch("");
      setProjectPage(0);
      setNotice("");
      setRecovering(false);
      setCodeFeedback(null);
      setCodePending(false);
      codePendingRef.current = false;
      codeRequest.current += 1;
      setError(EXPIRED_NOTICE);
    });
  }, []);

  const loadProjects = useCallback(async (owner: QueueOwner) => {
    const request = ++projectRequest.current;
    setProjectsLoading(true);
    setProjectsFailed(false);
    try {
      const list = await queueClient(owner).listProjectSummaries();
      if (isQueueOwnerCurrent(owner) && request === projectRequest.current) {
        projectsOwner.current = owner;
        setProjects(list);
      }
    } catch (reason) {
      if (isQueueOwnerCurrent(owner) && request === projectRequest.current) setProjectsFailed(true);
      if (isQueueOwnerCurrent(owner)) throw reason;
    } finally {
      if (request === projectRequest.current) setProjectsLoading(false);
    }
  }, []);

  const replay = useCallback((owner: QueueOwner) => {
    void replayQueued(owner, () => undefined).then(({ created }) => {
      if (created && isQueueOwnerCurrent(owner)) return loadProjects(owner);
    }).catch((reason) => {
      if (isQueueOwnerCurrent(owner)) setError(message(reason, "同步离线数据失败。"));
    });
  }, [loadProjects]);

  const recover = useCallback(async () => {
    if (!hasToken() || recoveryLock.current) return;
    recoveryLock.current = true;
    if (!booted.current) setRecovering(true);
    setError("");
    try {
      const current = await verifySession();
      const owner = currentQueueOwner();
      if (!current || !owner || current.id !== owner.id) return;
      setUser(current);
      if (!await renewSession() || !isQueueOwnerCurrent(owner)) return;
      replay(owner);
      await loadProjects(owner);
      return isQueueOwnerCurrent(owner);
    } catch (reason) {
      setError(message(reason, "恢复登录失败，请检查服务器连接后重试。"));
    } finally {
      booted.current = true;
      recoveryLock.current = false;
      setRecovering(false);
    }
  }, [loadProjects, replay]);

  const loadUnread = useCallback(async () => {
    const owner = currentQueueOwner();
    if (!owner) return;
    const scopedClient = queueClient(owner);
    try {
      const count = await scopedClient.notificationCount();
      if (!isQueueOwnerCurrent(owner)) return;
      setUnread(count);
    } catch (reason) {
      if (isQueueOwnerCurrent(owner)) setError(message(reason, "加载通知失败。"));
    }
  }, []);

  useDidShow(() => {
    const logoutNotice = consumeLogoutNotice();
    if (logoutNotice) setNotice(logoutNotice);
    void (async () => {
      if (await recover()) await loadUnread();
    })();
  });
  useDidHide(() => {
    setQuickOpen(false);
    setQuickQuery("");
    setProjectSearchFocus(false);
  });

  async function completeSignIn(current: User | null) {
    const owner = currentQueueOwner();
    if (!current || !owner || current.id !== owner.id) return;
    Taro.removeStorageSync(EXPIRY_NOTICE_KEY);
    projectsOwner.current = null;
    setProjects([]);
    setProjectsFailed(false);
    setQuickOpen(false);
    setQuickQuery("");
    setProjectSearchFocus(false);
    setUser(current);
    replay(owner);
    await loadProjects(owner);
    await loadUnread();
  }

  async function login() {
    if (authLock.current || codePendingRef.current) return;
    if (!identifier.trim()) return setError("请输入邮箱或用户名。");
    if (!password) return setError("请输入密码。");
    authLock.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const current = await authenticate("login", identifier.trim(), password);
      if (!current) return;
      setPassword("");
      await completeSignIn(current);
    } catch (reason) {
      if (reason instanceof ResceneApiError && (reason.status === 401 || reason.status === 403)) {
        setError("邮箱、用户名或密码不正确。");
      } else {
        setError(message(reason, "登录失败，请重试。"));
      }
    } finally {
      authLock.current = false;
      setBusy(false);
    }
  }

  async function register() {
    if (authLock.current || codePendingRef.current) return;
    const address = email.trim();
    if (!EMAIL_PATTERN.test(address)) {
      setError("请输入有效的邮箱地址。");
      return;
    }
    if (password.length < 12) {
      setError("密码至少 12 位。");
      return;
    }
    if (confirm !== password) {
      setError("两次输入的密码不一致。");
      return;
    }
    authLock.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const current = await authenticate("register", address, password);
      if (!current) return;
      setPassword("");
      setConfirm("");
      await completeSignIn(current);
    } catch (reason) {
      if (reason instanceof ResceneApiError && reason.status === 409) {
        setError("该邮箱已注册，请直接登录。");
      } else {
        setError(message(reason, "注册失败，请重试。"));
      }
    } finally {
      authLock.current = false;
      setBusy(false);
    }
  }

  async function sendCode() {
    if (authLock.current || codePendingRef.current || codeCooldown > 0 || Date.now() < cooldownUntil.current) return;
    const address = emailRef.current.trim();
    if (!EMAIL_PATTERN.test(address)) {
      setError("请输入有效的邮箱地址。");
      return;
    }
    const purpose = codePurpose(modeRef.current);
    const normalized = normalizeEmail(address);
    const editVersion = emailEditVersion.current;
    const request = ++codeRequest.current;
    codePendingRef.current = true;
    setCodePending(true);
    setError("");
    setNotice("");
    setCodeFeedback(null);
    try {
      await sendEmailCode(address, purpose);
      cooldownUntil.current = Date.now() + 60_000;
      setCodeCooldown(60);
      if (codeRequest.current === request
        && emailEditVersion.current === editVersion
        && codePurpose(modeRef.current) === purpose
        && normalizeEmail(emailRef.current) === normalized) {
        setCodeFeedback({ purpose, address: normalized, tone: "status", text: "验证码请求已受理。" });
      }
    } catch (reason) {
      if (codeRequest.current === request
        && emailEditVersion.current === editVersion
        && codePurpose(modeRef.current) === purpose
        && normalizeEmail(emailRef.current) === normalized) {
        setCodeFeedback({ purpose, address: normalized, tone: "error", text: codeError(reason, "验证码发送失败，请重试。") });
      }
    } finally {
      if (codeRequest.current === request) {
        codePendingRef.current = false;
        setCodePending(false);
      }
    }
  }

  async function loginWithCode() {
    if (authLock.current || codePendingRef.current) return;
    const address = email.trim();
    const value = code.trim();
    if (!EMAIL_PATTERN.test(address)) {
      setError("请输入有效的邮箱地址。");
      return;
    }
    if (!CODE_PATTERN.test(value)) {
      setError("请输入 6 位验证码。");
      return;
    }
    authLock.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const current = await authenticateWithCode(address, value);
      if (!current) return;
      setCode("");
      await completeSignIn(current);
    } catch (reason) {
      setError(codeError(reason, "登录失败，请重试。"));
    } finally {
      authLock.current = false;
      setBusy(false);
    }
  }

  async function resetPassword() {
    if (authLock.current || codePendingRef.current) return;
    const address = email.trim();
    const value = code.trim();
    if (!EMAIL_PATTERN.test(address)) {
      setError("请输入有效的邮箱地址。");
      return;
    }
    if (!CODE_PATTERN.test(value)) {
      setError("请输入 6 位验证码。");
      return;
    }
    if (password.length < 12) {
      setError("密码至少 12 位。");
      return;
    }
    if (confirm !== password) {
      setError("两次输入的密码不一致。");
      return;
    }
    authLock.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const current = await resetPasswordWithCode(address, value, password);
      if (!current) return;
      setCode("");
      setPassword("");
      setConfirm("");
      await completeSignIn(current);
    } catch (reason) {
      setError(codeError(reason, "密码重置失败，请重试。"));
    } finally {
      authLock.current = false;
      setBusy(false);
    }
  }

  const activeOwner = currentQueueOwner();
  const workspaceProjects = projectsOwner.current && activeOwner
    && projectsOwner.current.id === activeOwner.id
    && projectsOwner.current.generation === activeOwner.generation
    ? projects
    : [];
  const projectSortLabel = PROJECT_SORTS.find(item => item.id === projectPrefs.sort)?.label ?? "";
  const projectFilterLabel = PROJECT_FILTERS.find(item => item.id === projectFilter)?.label ?? "";
  const arrangedProjects = arrangeProjects(workspaceProjects, {
    query: search, filter: projectFilter, sort: projectPrefs.sort, direction: projectPrefs.direction,
  });
  const library = projectLibraryPage(arrangedProjects, "", projectPage);

  function openFocus(view: "new-project" | "claim-invite" | "notifications") {
    void Taro.navigateTo({
      url: `/pages/focus/index?view=${view}`,
      events: {
        "library-change": (change: { notice: string; clearSearch: boolean }) => {
          if (change.clearSearch) { setSearch(""); setProjectPage(0); }
          setError("");
          setNotice(change.notice);
        },
      },
      fail: () => setError("无法打开页面，请重试。"),
    });
  }

  function openSettings() {
    void Taro.navigateTo({ url: "/pages/settings/index", fail: () => setError("无法打开页面，请重试。") });
  }

  function reloadProjects() {
    const owner = currentQueueOwner();
    if (!owner) return;
    void loadProjects(owner).catch(() => undefined);
  }

  function closeQuickActions() {
    setQuickOpen(false);
    setQuickQuery("");
  }

  function clearStaleWorkspace() {
    closeQuickActions();
    setProjectSearchFocus(false);
    projectsOwner.current = null;
    setProjects([]);
    setProjectsLoading(false);
    setProjectsFailed(false);
    setUnread(0);
    setSearch("");
    setProjectPage(0);
  }

  function chooseQuickProject(project: ProjectSummary) {
    closeQuickActions();
    openProject(project, projectsOwner.current, () => setError("无法打开页面，请重试。"), clearStaleWorkspace);
  }

  function runQuickAction(id: QuickActionDestination) {
    if (id === "new-project") { openFocus("new-project"); return; }
    if (id === "claim-invite") { openFocus("claim-invite"); return; }
    if (id === "projects") { setProjectSearchFocus(true); return; }
    if (id === "notifications") { openFocus("notifications"); return; }
    openSettings();
  }

  function switchMode(next: AuthMode) {
    if (authLock.current || codePendingRef.current) return;
    modeRef.current = next;
    setMode(next);
    setCode("");
    setPassword("");
    setConfirm("");
    setShowPassword(false);
    setShowConfirm(false);
    setCodeFeedback(null);
    codeRequest.current += 1;
    setError("");
    setNotice("");
  }

  if (startup) {
    return <Screen><StartupSplash /></Screen>;
  }

  if (recovering) {
    return <Screen><Text className="muted">正在恢复登录…</Text></Screen>;
  }

  if (!user && !currentQueueOwner()) {
    const authBusy = busy || codePending;
    const codeFeedbackVisible = codeFeedback
      && codeFeedback.purpose === codePurpose(mode)
      && codeFeedback.address === normalizeEmail(email)
      ? codeFeedback
      : null;
    return (
      <Screen variant="auth">
        <View className="auth-shell">
          <View className="auth-stack">
            <View className="auth-brand">
              <Image className="auth-brand-icon" src={icon} mode="aspectFit" aria-hidden />
              <Text className="auth-brand-name">ReScene</Text>
            </View>
            <View className="auth-card">
              <View className="auth-heading">
                <Text className="auth-title" aria-role="heading">{AUTH_TITLES[mode]}</Text>
                <Text className="auth-description">{AUTH_DESCRIPTIONS[mode]}</Text>
              </View>
              {mode === "login" ? (
                <>
                  <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="auth-button auth-outline" disabled={authBusy} onClick={() => switchMode("code")}>使用邮箱验证码登录</Button>
                  <View className="auth-divider">
                    <View className="auth-divider-line" />
                    <Text className="auth-divider-text">或使用密码登录</Text>
                    <View className="auth-divider-line" />
                  </View>
                </>
              ) : null}
              <View className="auth-fields">
                {mode === "login" ? (
                  <View className="field">
                    <Label className="label" for="auth-identifier">邮箱或用户名</Label>
                    <Input id="auth-identifier" className="input" aria-label="邮箱或用户名" placeholder="邮箱或用户名"
                      value={identifier} onInput={(event) => setIdentifier(event.detail.value)} />
                  </View>
                ) : (
                  <View className="field">
                    <Label className="label" for="auth-email">邮箱</Label>
                    <Input id="auth-email" className="input" aria-label="邮箱" placeholder="name@example.com"
                      value={email} onInput={(event) => {
                        const value = event.detail.value;
                        const nextAddress = normalizeEmail(value);
                        if (nextAddress !== normalizeEmail(emailRef.current)) emailEditVersion.current += 1;
                        emailRef.current = value;
                        setEmail(value);
                        setCodeFeedback(current => current && current.address !== nextAddress ? null : current);
                      }} />
                  </View>
                )}
                {mode === "login" ? (
                  <View className="field">
                    <View className="auth-label-row">
                      <Label className="label" for="auth-password">密码</Label>
                      <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="auth-link" disabled={authBusy} onClick={() => switchMode("reset")}>忘记密码</Button>
                    </View>
                    <View className="input-group">
                      <Input id="auth-password" className="input input-group-field" aria-label="密码"
                        password={!showPassword} value={password} onInput={(event) => setPassword(event.detail.value)}
                        confirmType="go" onConfirm={() => void login()} />
                      <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost input-group-action" aria-label={showPassword ? "隐藏密码" : "显示密码"}
                        onClick={() => setShowPassword(!showPassword)}><View className={`eye-icon${showPassword ? " eye-icon-off" : ""}`} /></Button>
                    </View>
                  </View>
                ) : null}
                {mode === "register" ? (
                  <View className="auth-password-group">
                    <View className="auth-fields-stack">
                      <View className="field">
                        <Label className="label" for="auth-password">密码</Label>
                        <View className="input-group">
                          <Input id="auth-password" className="input input-group-field" aria-label="密码" aria-describedby="auth-password-hint"
                            password={!showPassword} value={password} onInput={(event) => setPassword(event.detail.value)} />
                          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost input-group-action" aria-label={showPassword ? "隐藏密码" : "显示密码"}
                        onClick={() => setShowPassword(!showPassword)}><View className={`eye-icon${showPassword ? " eye-icon-off" : ""}`} /></Button>
                        </View>
                      </View>
                      <View className="field">
                        <Label className="label" for="auth-confirm">确认密码</Label>
                        <View className="input-group">
                          <Input id="auth-confirm" className="input input-group-field" aria-label="确认密码" aria-describedby="auth-password-hint"
                            password={!showConfirm} value={confirm} onInput={(event) => setConfirm(event.detail.value)}
                            confirmType="go" onConfirm={() => void register()} />
                          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost input-group-action" aria-label={showConfirm ? "隐藏密码" : "显示密码"}
                        onClick={() => setShowConfirm(!showConfirm)}><View className={`eye-icon${showConfirm ? " eye-icon-off" : ""}`} /></Button>
                        </View>
                      </View>
                    </View>
                    <Text id="auth-password-hint" className="field-hint">至少 12 位。</Text>
                  </View>
                ) : null}
                {mode === "code" || mode === "reset" ? (
                  <View className="field">
                    <Label className="label" for="auth-code">验证码</Label>
                    <View className="code-row">
                      <Input id="auth-code" className="input" type="number" maxlength={6} aria-label="6 位验证码"
                        placeholder="6 位验证码" value={code} onInput={(event) => setCode(event.detail.value)}
                        confirmType={mode === "code" ? "go" : undefined}
                        onConfirm={mode === "code" ? () => void loginWithCode() : undefined} />
                      <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="auth-button auth-outline code-send" loading={codePending}
                        disabled={codePending || busy || codeCooldown > 0} onClick={() => void sendCode()}>
                        {codeCooldown > 0 ? `${codeCooldown} 秒后重发` : codePending ? "发送中…" : "发送验证码"}
                      </Button>
                    </View>
                    {codeFeedbackVisible ? (
                      <Text className={`field-hint${codeFeedbackVisible.tone === "error" ? " error" : " success-state"}`}
                        aria-role={codeFeedbackVisible.tone === "error" ? "alert" : "status"}
                        aria-live={codeFeedbackVisible.tone === "error" ? "assertive" : "polite"}>
                        {codeFeedbackVisible.text}
                      </Text>
                    ) : null}
                  </View>
                ) : null}
                {mode === "reset" ? (
                  <>
                    <View className="field">
                      <Label className="label" for="auth-new-password">新密码</Label>
                      <View className="input-group">
                        <Input id="auth-new-password" className="input input-group-field" aria-label="新密码" aria-describedby="auth-password-hint"
                          password={!showPassword} value={password} onInput={(event) => setPassword(event.detail.value)} />
                        <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost input-group-action" aria-label={showPassword ? "隐藏密码" : "显示密码"}
                        onClick={() => setShowPassword(!showPassword)}><View className={`eye-icon${showPassword ? " eye-icon-off" : ""}`} /></Button>
                      </View>
                      <Text id="auth-password-hint" className="field-hint">至少 12 位。</Text>
                    </View>
                    <View className="field">
                      <Label className="label" for="auth-new-confirm">确认新密码</Label>
                      <View className="input-group">
                        <Input id="auth-new-confirm" className="input input-group-field" aria-label="确认新密码"
                          password={!showConfirm} value={confirm} onInput={(event) => setConfirm(event.detail.value)}
                          confirmType="go" onConfirm={() => void resetPassword()} />
                        <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost input-group-action" aria-label={showConfirm ? "隐藏密码" : "显示密码"}
                        onClick={() => setShowConfirm(!showConfirm)}><View className={`eye-icon${showConfirm ? " eye-icon-off" : ""}`} /></Button>
                      </View>
                    </View>
                  </>
                ) : null}
              </View>
              {error ? <Text className="error auth-feedback" aria-role="alert" aria-live="assertive">{error} · {serverLabel()}</Text> : null}
              {notice ? <Text className="success-state auth-feedback" aria-role="status" aria-live="polite">{notice}</Text> : null}
              {mode === "login" ? (
                <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="auth-button auth-primary" loading={busy} disabled={authBusy} onClick={() => void login()}>{busy ? "正在登录…" : "登录"}</Button>
              ) : null}
              {mode === "code" ? (
                <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="auth-button auth-primary" loading={busy} disabled={authBusy} onClick={() => void loginWithCode()}>{busy ? "正在登录…" : "登录"}</Button>
              ) : null}
              {mode === "reset" ? (
                <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="auth-button auth-primary" loading={busy} disabled={authBusy} onClick={() => void resetPassword()}>{busy ? "正在重置…" : "重置并登录"}</Button>
              ) : null}
              {mode === "register" ? (
                <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="auth-button auth-primary" loading={busy} disabled={authBusy} onClick={() => void register()}>{busy ? "正在创建…" : "创建账号"}</Button>
              ) : null}
              <View className="auth-switch">
                {mode === "login" ? <>
                  <Text className="auth-switch-text">还没有账号？</Text>
                  <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="auth-link" disabled={authBusy} onClick={() => switchMode("register")}>注册账号</Button>
                </> : null}
                {mode === "register" ? <>
                  <Text className="auth-switch-text">已有账号？</Text>
                  <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="auth-link" disabled={authBusy} onClick={() => switchMode("login")}>返回登录</Button>
                </> : null}
                {mode === "code" ? <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="auth-link" disabled={authBusy} onClick={() => switchMode("login")}>使用密码登录</Button> : null}
                {mode === "reset" ? <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="auth-link" disabled={authBusy} onClick={() => switchMode("login")}>返回登录</Button> : null}
              </View>
            </View>
            {hasToken() ? (
              <View className="auth-session">
                <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="auth-link" disabled={authBusy} onClick={() => void recover()}>重试恢复登录</Button>
                <Text className="auth-queue-notice">{QUEUE_PAUSED}</Text>
              </View>
            ) : null}
          </View>
        </View>
      </Screen>
    );
  }

  const quickMatches = quickActionMatches(workspaceProjects, quickQuery);
  const quickActions = quickMatches.actions;
  const quickProjects = quickMatches.projects;
  // Load, empty, and failure are distinct: never present a still-loading or
  // failed list as "no matches" or as a genuinely empty account.
  const projectHint = projectsLoading && !workspaceProjects.length
    ? "正在加载项目…"
    : projectsFailed && !workspaceProjects.length
      ? "项目加载失败，请稍后重试。"
      : !workspaceProjects.length
        ? "还没有项目。"
        : null;
  const quickNoResults = !projectHint && quickActions.length === 0 && quickProjects.length === 0;

  return (
    <Screen withNav>
      <View className="page-head">
        <View className="page-head-copy">
          <Text className="title">项目</Text>
          <Text className="page-description">上传素材、创建重建任务并查看结果。</Text>
        </View>
        <View className="page-actions">
          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button" onClick={() => openFocus("new-project")}>新建项目</Button>
          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" onClick={() => openFocus("claim-invite")}>领取邀请</Button>
        </View>
        <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact quick-actions-toggle" onClick={() => {
          if (quickOpen) closeQuickActions();
          else { setQuickQuery(""); setQuickOpen(true); }
        }}>{QUICK_ACTION_COPY.title}</Button>
      </View>
      {quickOpen ? <View className="quick-actions">
        <View className="quick-actions-head">
          <Text className="label">{QUICK_ACTION_COPY.title}</Text>
          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact" onClick={closeQuickActions}>收起</Button>
        </View>
        <Input className="input" value={quickQuery} placeholder={QUICK_ACTION_COPY.search} aria-label={QUICK_ACTION_COPY.search}
          onInput={event => setQuickQuery(event.detail.value)} />
        <View className="quick-action-list">
          {quickActions.map(action => <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} key={action.id} className="button ghost quick-action-item" onClick={() => {
            closeQuickActions();
            runQuickAction(action.id);
          }}>{action.label}</Button>)}
          {quickProjects.length ? <>
            <Text className="quick-action-group-label">项目</Text>
            {quickProjects.map(project => <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} key={project.id} className="button ghost quick-action-item" onClick={() => chooseQuickProject(project)}>{project.name}</Button>)}
          </> : null}
          {projectHint ? <Text className="quick-actions-empty">{projectHint}</Text> : null}
          {quickNoResults ? <Text className="quick-actions-empty">{QUICK_ACTION_COPY.noResults}</Text> : null}
        </View>
      </View> : null}
      <View className="card collection-toolbar">
        <View className="field">
          <Text className="label">搜索项目</Text>
          <Input className="input" value={search} focus={projectSearchFocus} onBlur={() => setProjectSearchFocus(false)}
            onInput={(event) => { setSearch(event.detail.value); setProjectPage(0); }} />
        </View>
        <View className="collection-selects">
          <Picker mode="selector" range={PROJECT_FILTERS.map(item => item.label)}
            value={Math.max(0, PROJECT_FILTERS.findIndex(item => item.id === projectFilter))}
            onChange={(event) => {
              const option = PROJECT_FILTERS[Number(event.detail.value)];
              if (option) { setProjectFilter(option.id); setProjectPage(0); }
            }}>
            <View className="collection-select" aria-label={`筛选：${projectFilterLabel}`}>筛选：{projectFilterLabel} ▾</View>
          </Picker>
          <Picker mode="selector" range={PROJECT_SORTS.map(item => item.label)}
            value={Math.max(0, PROJECT_SORTS.findIndex(item => item.id === projectPrefs.sort))}
            onChange={(event) => {
              const option = PROJECT_SORTS[Number(event.detail.value)];
              if (option) updateProjectPrefs({ sort: option.id, direction: defaultDirection(PROJECT_SORTS, option.id) });
            }}>
            <View className="collection-select" aria-label={`排序：${projectSortLabel}`}>排序：{projectSortLabel} ▾</View>
          </Picker>
        </View>
        <View className="collection-actions">
          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact collection-direction"
            aria-label={`当前按${projectSortLabel}${projectPrefs.direction === "asc" ? "升序" : "降序"}，点击切换`}
            onClick={() => updateProjectPrefs({ direction: projectPrefs.direction === "asc" ? "desc" : "asc" })}>
            {projectPrefs.direction === "asc" ? "升序 ↑" : "降序 ↓"}
          </Button>
          <View className="collection-views" role="group" aria-label="显示方式">
            {PROJECT_VIEWS.map(view => <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} key={view.id}
              className={`button ghost compact${projectPrefs.view === view.id ? " selected" : ""}`}
              aria-pressed={projectPrefs.view === view.id}
              onClick={() => updateProjectPrefs({ view: view.id })}>{view.label}</Button>)}
          </View>
        </View>
      </View>
      <View className={projectPrefs.view === "tiles" ? "project-tiles" : "project-rows"}>
        {library.items.map((project) => <ProjectTile key={project.id} project={project} view={projectPrefs.view} owner={projectsOwner.current}
          onError={() => setError("无法打开页面，请重试。")} onStale={clearStaleWorkspace} />)}
      </View>
      {library.pages > 1 ? <View className="page-controls">
        <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact" disabled={library.index === 0} onClick={() => setProjectPage(library.index - 1)}>上一页</Button>
        <Text className="muted">第 {library.index + 1} / {library.pages} 页</Text>
        <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact" disabled={library.index + 1 === library.pages} onClick={() => setProjectPage(library.index + 1)}>下一页</Button>
      </View> : null}
      <Text className="collection-foot" aria-live="polite">
        {collectionSummary(arrangedProjects.length, workspaceProjects.length, "个项目", projectSortLabel, projectPrefs.direction)}
      </Text>
      {projectsLoading && !workspaceProjects.length ? <View className="skeleton-stack" aria-live="polite">
        <Text className="muted">正在加载项目…</Text>
        <View className="skeleton-line" />
        <View className="skeleton-line short" />
      </View> : null}
      {projectsFailed && !workspaceProjects.length ? <View className="empty-state" role="status">
        <Text className="error">项目加载失败，请稍后重试。</Text>
        <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" onClick={reloadProjects}>重试加载</Button>
      </View> : null}
      {!projectsLoading && !projectsFailed && !workspaceProjects.length ? <View className="empty-state">
        <Text>还没有项目。创建第一个项目开始上传素材。</Text>
        <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button" onClick={() => openFocus("new-project")}>新建项目</Button>
      </View> : null}
      {library.count === 0 && (search.trim() || projectFilter !== "all") && workspaceProjects.length ? <View className="empty-state">
        <Text>没有符合条件的内容。</Text>
        <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" onClick={() => {
          setSearch(""); setProjectFilter("all"); setProjectPage(0);
        }}>清除筛选</Button>
      </View> : null}
      {legacyQueue ? <Text className="muted">{LEGACY_QUEUE_NOTICE}</Text> : null}
      {error ? <Text className="error">{error}</Text> : null}
      {notice ? <Text>{notice}</Text> : null}
      <BottomNav current="projects" notificationCount={unread} />
    </Screen>
  );
}

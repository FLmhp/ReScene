import icon from "../../assets/icon.png";
import { AssetThumbnail } from "../../asset-thumbnail";
import { Screen } from "../../screen";
import { StartupSplash, useLaunchStartup } from "../../startup";
import { explainError, ResceneApiError } from "@rescene/api-client";
import {
  PROJECT_FILTERS, PROJECT_PREFS_KEY, PROJECT_SORTS, PROJECT_VIEWS,
  arrangeProjects, collectionSummary, defaultDirection, formatDateTime, parseProjectPrefs, projectLibraryPage,
  projectState, QUICK_ACTION_COPY, quickActionMatches, type Project, type ProjectFilter,
  type ProjectSummary, type ProjectView, type QuickActionDestination, type User,
} from "@rescene/schemas";
import { Button, Image, Input, Picker, Text, View } from "@tarojs/components";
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
  register: "注册",
};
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
    return <View className="project-row project-row-compact" role="button" onClick={open}>
      <Text className="label project-row-name">{project.name}</Text>
      <View className="project-row-end"><ProjectStatus project={project} /><Text className="project-chevron" aria-hidden>›</Text></View>
    </View>;
  }
  if (view === "tiles") {
    return <View className="project-card" role="button" onClick={open}>
      <View className="project-card-cover">{project.cover ? <AssetThumbnail asset={project.cover} /> : <View className="preview-image preview-placeholder"><Text>项目</Text></View>}</View>
      <View className="project-card-body">
        <Text className="label project-row-name">{project.name}</Text>
        <ProjectStatus project={project} />
        <Text className="muted">{project.asset_count} 个素材 · 更新 {updated}</Text>
      </View>
    </View>;
  }
  if (view === "detail") {
    return <View className="project-row project-row-detail" role="button" onClick={open}>
      {project.cover ? <View className="project-cover"><AssetThumbnail asset={project.cover} /></View> : <View className="project-cover preview-placeholder"><Text>项目</Text></View>}
      <View className="project-tile-body">
        <View className="project-row-title"><Text className="label">{project.name}</Text><ProjectStatus project={project} /></View>
        <Text className="muted">{project.asset_count} 个素材 · {project.job_count} 个任务 · {ROLE_LABEL[project.effective_role]}</Text>
        <Text className="muted">更新 {updated} · 创建 {formatDateTime(project.created_at)}</Text>
      </View>
    </View>;
  }
  return <View className="project-tile" role="button" onClick={open}>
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
    if (authLock.current) return;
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
    if (authLock.current) return;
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
    if (codeCooldown > 0 || codePending) return;
    const address = email.trim();
    if (!EMAIL_PATTERN.test(address)) {
      setError("请输入有效的邮箱地址。");
      return;
    }
    const request = ++codeRequest.current;
    setCodePending(true);
    setError("");
    setNotice("");
    try {
      await sendEmailCode(address, mode === "reset" ? "reset" : "login");
      if (codeRequest.current !== request) return;
      setCodeCooldown(60);
      setNotice("验证码已发送，请检查邮箱");
    } catch (reason) {
      if (codeRequest.current === request) setError(codeError(reason, "验证码发送失败，请重试。"));
    } finally {
      if (codeRequest.current === request) setCodePending(false);
    }
  }

  async function loginWithCode() {
    if (authLock.current) return;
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
    if (authLock.current) return;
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
    setMode(next);
    setCode("");
    setPassword("");
    setConfirm("");
    setShowPassword(false);
    setCodeCooldown(0);
    setCodePending(false);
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
    return (
      <Screen>
        <View className="card auth-card">
          <View className="brand-lockup">
            <Image className="brand-icon" src={icon} mode="aspectFit" />
            <Text className="brand-name">ReScene</Text>
          </View>
          <Text className="auth-title">{AUTH_TITLES[mode]}</Text>
          {mode === "login" ? (
            <>
              <Text className="label">邮箱或用户名</Text>
              <Input className="input" placeholder="邮箱或用户名" value={identifier} onInput={(event) => setIdentifier(event.detail.value)} />
            </>
          ) : (
            <>
              <Text className="label">邮箱</Text>
              <Input className="input" placeholder="name@example.com" value={email} onInput={(event) => setEmail(event.detail.value)} />
            </>
          )}
          {mode === "login" || mode === "register" ? (
            <>
              <Text className="label">{mode === "login" ? "密码" : "密码（至少 12 位）"}</Text>
              <Input className="input" password={!showPassword} value={password} onInput={(event) => setPassword(event.detail.value)} />
              <Button className="button ghost compact" onClick={() => setShowPassword(!showPassword)}>{showPassword ? "隐藏密码" : "显示密码"}</Button>
              {mode === "register" ? (
                <>
                  <Text className="label">确认密码</Text>
                  <Input className="input" password value={confirm} onInput={(event) => setConfirm(event.detail.value)} />
                </>
              ) : null}
            </>
          ) : null}
          {mode === "code" || mode === "reset" ? (
            <>
              <Text className="label">验证码</Text>
              <View className="code-row">
                <Input className="input" type="number" maxlength={6} placeholder="6 位验证码" value={code} onInput={(event) => setCode(event.detail.value)} />
                <Button className="button ghost compact" loading={codePending} disabled={codePending || codeCooldown > 0} onClick={() => void sendCode()}>
                  {codeCooldown > 0 ? `${codeCooldown} 秒后重发` : codePending ? "发送中…" : "发送验证码"}
                </Button>
              </View>
            </>
          ) : null}
          {mode === "reset" ? (
            <>
              <Text className="label">新密码（至少 12 位）</Text>
              <Input className="input" password={!showPassword} value={password} onInput={(event) => setPassword(event.detail.value)} />
              <Text className="label">确认新密码</Text>
              <Input className="input" password={!showPassword} value={confirm} onInput={(event) => setConfirm(event.detail.value)} />
              <Button className="button ghost compact" onClick={() => setShowPassword(!showPassword)}>{showPassword ? "隐藏密码" : "显示密码"}</Button>
            </>
          ) : null}
          {mode === "login" ? (
            <>
              <Button className="button" loading={busy} disabled={busy} onClick={() => void login()}>{busy ? "正在登录…" : "登录"}</Button>
              <View className="auth-actions">
                <Button className="button ghost compact" onClick={() => switchMode("code")}>使用邮箱验证码登录</Button>
                <Button className="button ghost compact" onClick={() => switchMode("reset")}>忘记密码</Button>
              </View>
              <Button className="button ghost" onClick={() => switchMode("register")}>注册账号</Button>
            </>
          ) : null}
          {mode === "code" ? (
            <>
              <Button className="button" loading={busy} disabled={busy} onClick={() => void loginWithCode()}>{busy ? "正在登录…" : "登录"}</Button>
              <Button className="button ghost" onClick={() => switchMode("login")}>使用密码登录</Button>
            </>
          ) : null}
          {mode === "reset" ? (
            <>
              <Button className="button" loading={busy} disabled={busy} onClick={() => void resetPassword()}>{busy ? "正在重置…" : "重置并登录"}</Button>
              <Button className="button ghost" onClick={() => switchMode("login")}>返回登录</Button>
            </>
          ) : null}
          {mode === "register" ? (
            <>
              <Button className="button" loading={busy} disabled={busy} onClick={() => void register()}>{busy ? "正在注册…" : "注册"}</Button>
              <Button className="button ghost" onClick={() => switchMode("login")}>已有账号，登录</Button>
            </>
          ) : null}
          {hasToken() ? <Button className="button ghost" onClick={() => void recover()}>重试恢复登录</Button> : null}
          {error ? <Text className="error">{error} · {serverLabel()}</Text> : null}
          {notice ? <Text className="success-state">{notice}</Text> : null}
        </View>
        {hasToken() ? <Text className="muted">{QUEUE_PAUSED}</Text> : null}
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
    <Screen>
      <Text className="title">项目列表</Text>
      <Button className="button ghost compact quick-actions-toggle" onClick={() => {
        if (quickOpen) closeQuickActions();
        else { setQuickQuery(""); setQuickOpen(true); }
      }}>{QUICK_ACTION_COPY.title}</Button>
      <View className="library-actions">
        <Button className="button" onClick={() => openFocus("new-project")}>新建项目</Button>
        <Button className="button ghost compact" onClick={() => openFocus("claim-invite")}>领取邀请</Button>
      </View>
      {quickOpen ? <View className="quick-actions">
        <View className="quick-actions-head">
          <Text className="label">{QUICK_ACTION_COPY.title}</Text>
          <Button className="button ghost compact" onClick={closeQuickActions}>收起</Button>
        </View>
        <Input className="input" value={quickQuery} placeholder={QUICK_ACTION_COPY.search} aria-label={QUICK_ACTION_COPY.search}
          onInput={event => setQuickQuery(event.detail.value)} />
        <View className="quick-action-list">
          {quickActions.map(action => <Button key={action.id} className="button ghost quick-action-item" onClick={() => {
            closeQuickActions();
            runQuickAction(action.id);
          }}>{action.label}</Button>)}
          {quickProjects.length ? <>
            <Text className="quick-action-group-label">项目</Text>
            {quickProjects.map(project => <Button key={project.id} className="button ghost quick-action-item" onClick={() => chooseQuickProject(project)}>{project.name}</Button>)}
          </> : null}
          {projectHint ? <Text className="quick-actions-empty">{projectHint}</Text> : null}
          {quickNoResults ? <Text className="quick-actions-empty">{QUICK_ACTION_COPY.noResults}</Text> : null}
        </View>
      </View> : null}
      <View className="library-top">
        <Button className="button ghost compact" onClick={() => openFocus("notifications")}>通知（{unread}）</Button>
        <Button className="button ghost compact" onClick={openSettings}>设置</Button>
      </View>
      <View className="collection-toolbar">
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
          <Button className="button ghost compact collection-direction"
            aria-label={`当前按${projectSortLabel}${projectPrefs.direction === "asc" ? "升序" : "降序"}，点击切换`}
            onClick={() => updateProjectPrefs({ direction: projectPrefs.direction === "asc" ? "desc" : "asc" })}>
            {projectPrefs.direction === "asc" ? "升序 ↑" : "降序 ↓"}
          </Button>
          <View className="collection-views" role="group" aria-label="显示方式">
            {PROJECT_VIEWS.map(view => <Button key={view.id}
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
        <Button className="button ghost compact" disabled={library.index === 0} onClick={() => setProjectPage(library.index - 1)}>上一页</Button>
        <Text className="muted">第 {library.index + 1} / {library.pages} 页</Text>
        <Button className="button ghost compact" disabled={library.index + 1 === library.pages} onClick={() => setProjectPage(library.index + 1)}>下一页</Button>
      </View> : null}
      <Text className="collection-foot" aria-live="polite">
        {collectionSummary(arrangedProjects.length, workspaceProjects.length, "个项目", projectSortLabel, projectPrefs.direction)}
      </Text>
      {library.count === 0 ? <View className="collection-empty">
        {search.trim() || projectFilter !== "all"
          ? <><Text className="muted">没有符合条件的内容。</Text><Button className="button ghost compact" onClick={() => {
            setSearch(""); setProjectFilter("all"); setProjectPage(0);
          }}>清除筛选</Button></>
          : <Text className="muted">{projectsLoading
            ? "正在加载项目…"
            : projectsFailed
              ? "项目加载失败，请稍后重试。"
              : "还没有项目。创建第一个项目开始上传素材。"}</Text>}
      </View> : null}
      {legacyQueue ? <Text className="muted">{LEGACY_QUEUE_NOTICE}</Text> : null}
      {error ? <Text className="error">{error}</Text> : null}
      {notice ? <Text>{notice}</Text> : null}
    </Screen>
  );
}

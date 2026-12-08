import type { AppearanceSectionId } from "@rescene/design-tokens";
import { legalDocuments, type LegalDocumentId } from "@rescene/schemas";
import * as SplashScreen from "expo-splash-screen";
import { useCallback, useEffect, useRef, useState, type PropsWithChildren } from "react";
import {
  AccessibilityInfo,
  AppState,
  BackHandler,
  KeyboardAvoidingView,
  Linking,
  Platform,
  StatusBar,
  View,
  type LayoutChangeEvent,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";

import {
  apiBaseUrl,
  clearSession,
  client,
  currentQueueOwner,
  discardSession,
  onSessionExpired,
  restoreSession,
  sessionExpiry,
  type RestoredSession,
} from "./api";
import { AdminScreen } from "./screens/Admin";
import { JobScreen } from "./screens/Job";
import { LoginScreen, type AuthMode } from "./screens/Login";
import { ProjectScreen, type ProjectDraft } from "./screens/Project";
import { ProjectsScreen } from "./screens/Projects";
import {
  AccountSettingsScreen,
  LegalDocumentScreen,
  LegalScreen,
  NotificationSettingsScreen,
  PasswordSettingsScreen,
  SettingsScreen,
  type SettingsCategory,
} from "./screens/Settings";
import { ViewerScreen } from "./screens/ViewerScreen";
import { AppearanceProvider, useAppearance } from "./appearance";
import { Layer, StackHost, type StackTransition } from "./StackHost";
import { StartupSplash } from "./StartupSplash";
import { AppearanceScreen, Busy, Button, ConfirmProvider, ErrorText, ScaledText as Text, Screen, TabBar, useTextStyles, type TabBarItem } from "./ui";

type RootPage = "projects" | "new-project" | "claim-invite" | "notifications";
type SettingsPage = "settings" | "settings-account" | "settings-password" | "settings-notifications" | "settings-legal";
type JobPage = "job-logs" | "result" | "downloads" | "shares";
type Route =
  | { name: RootPage | SettingsPage | "configure" | JobPage }
  | { name: "project-management"; section?: "members" | "settings" }
  | { name: "settings-appearance"; section?: AppearanceSectionId }
  | { name: "settings-legal-document"; documentId: LegalDocumentId }
  | { name: "project"; id: string; label: string; draft?: ProjectDraft }
  | { name: "job"; id: string; entry: "job" | "result" }
  | { name: "viewer"; reconstructionId: string }
  | { name: "admin" };

type Session = "loading" | "signed-in" | "signed-out" | "offline";

const RETRY_AFTER_MS = 5 * 60_000;
const MAX_WAIT_MS = 6 * 60 * 60_000;
const SPLASH_TIMEOUT_MS = 8_000;

const DEEP_LINK_ROUTES: Record<string, RootPage> = {
  projects: "projects",
  "new-project": "new-project",
  notifications: "notifications",
};

/** Only the three published entry points may navigate; everything else is ignored. */
function parseDeepLink(url: string): RootPage | null {
  const match = /^rescene:\/\/([^/?#]+)/i.exec(url);
  return match ? DEEP_LINK_ROUTES[match[1]!.toLowerCase()] ?? null : null;
}

const ROUTE_TITLES: Record<string, string> = {
  projects: "项目列表",
  "new-project": "新建项目",
  "claim-invite": "领取邀请",
  notifications: "通知",
  settings: "设置",
  "settings-account": "账户与安全",
  "settings-password": "修改密码",
  "settings-notifications": "通知偏好",
  "settings-appearance": "外观",
  "settings-legal": "协议与许可",
  configure: "配置重建",
  "project-management": "项目管理",
  job: "任务详情",
  "job-logs": "运行日志",
  result: "成果详情",
  downloads: "下载与校验",
  shares: "分享管理",
  viewer: "三维场景",
  admin: "管理控制台",
};

const SETTINGS_ROUTES: Record<Exclude<SettingsCategory, "appearance">, SettingsPage> = {
  account: "settings-account",
  notifications: "settings-notifications",
  legal: "settings-legal",
};

function routeTitle(route: Route): string {
  if (route.name === "project") return route.label;
  if (route.name === "settings-legal-document") {
    return legalDocuments.find((document) => document.id === route.documentId)?.title ?? "协议与许可";
  }
  return ROUTE_TITLES[route.name] ?? "ReScene";
}

/** Stable key for navigation transitions; drafts and queries must not retrigger one. */
function routeIdentity(route: Route): string {
  if (route.name === "project") return `project:${route.id}`;
  if (route.name === "job") return `job:${route.id}`;
  if (route.name === "settings-appearance") return `appearance:${route.section ?? ""}`;
  if (route.name === "settings-legal-document") return `legal:${route.documentId}`;
  if (route.name === "project-management") return `management:${route.section ?? ""}`;
  if (route.name === "viewer") return `viewer:${route.reconstructionId}`;
  return route.name;
}

function lastIndexWhere<T>(items: readonly T[], predicate: (item: T) => boolean): number {
  for (let index = items.length - 1; index >= 0; index -= 1) {
    if (predicate(items[index]!)) return index;
  }
  return -1;
}

function OfflineSession({ notice, onRetry, onForget }: { notice: string; onRetry: () => void; onForget: () => void }) {
  const textStyles = useTextStyles();
  return (
    <Screen title="无法验证会话">
      <ErrorText>{notice || "无法连接服务器，请检查网络后重试。"}</ErrorText>
      <Text style={textStyles.muted}>服务器地址：{apiBaseUrl}</Text>
      <Button label="重试" onPress={onRetry} />
      <Button label="清除本地会话" onPress={onForget} tone="ghost" />
    </Screen>
  );
}

type AppearanceFrameProps = PropsWithChildren<{ auth?: boolean; onLayout?: (event: LayoutChangeEvent) => void }>;

function AppearanceFrame({ children, auth = false, onLayout }: AppearanceFrameProps) {
  const { theme, dark } = useAppearance();
  // The anonymous auth route sits on the deeper muted surface; every other
  // state, including restoring and offline, keeps the established background.
  const background = auth ? theme.bgDeep : theme.bg;
  return (
    <SafeAreaView onLayout={onLayout} style={{ flex: 1, backgroundColor: background }}>
      <StatusBar barStyle={dark ? "light-content" : "dark-content"} />
      <KeyboardAvoidingView behavior={Platform.OS === "ios" ? "padding" : undefined} style={{ flex: 1 }}>
        <View style={{ backgroundColor: background, flex: 1 }}>{children}</View>
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}

export function AppRoot() {
  const [session, setSession] = useState<Session>("loading");
  const [routes, setRoutes] = useState<Route[]>([{ name: "projects" }]);
  const [settingsQuery, setSettingsQuery] = useState("");
  const [authMode, setAuthMode] = useState<AuthMode>("login");
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);
  const [materialsRequest, setMaterialsRequest] = useState(0);
  const [unread, setUnread] = useState(0);
  const [notificationDetailOpen, setNotificationDetailOpen] = useState(false);
  const navState = useRef<{ signature: string; depth: number; transition: StackTransition }>({
    signature: "",
    depth: 0,
    transition: "replace",
  });
  const route = routes[routes.length - 1]!;
  const sessionRef = useRef<Session>("loading");
  sessionRef.current = session;
  const pendingDeepLink = useRef<RootPage | null>(null);
  const lastDeepLink = useRef<{ url: string; at: number } | null>(null);
  const splashHidden = useRef(false);
  const splashAnimationStarted = useRef(false);
  const splashLayoutReady = useRef(false);
  const splashLogoSettled = useRef(false);
  const splashDestinationCommitted = useRef(false);
  const [startupPending, setStartupPending] = useState(Platform.OS === "android");
  const [splashAnimate, setSplashAnimate] = useState(false);

  const hideSplash = useCallback(() => {
    if (splashHidden.current) return;
    splashHidden.current = true;
    void SplashScreen.hideAsync()
      .then(() => {
        // Only the Android hand-off plays a scan, and only once.
        if (Platform.OS !== "android" || splashAnimationStarted.current) return;
        splashAnimationStarted.current = true;
        setSplashAnimate(true);
      })
      .catch(() => undefined);
  }, []);

  const maybeHideSplash = useCallback(() => {
    if (Platform.OS !== "android") return;
    if (!splashLayoutReady.current) return;
    if (!splashLogoSettled.current && !splashDestinationCommitted.current) return;
    hideSplash();
  }, [hideSplash]);

  const handleFrameLayout = useCallback(() => {
    if (Platform.OS !== "android") return;
    splashLayoutReady.current = true;
    maybeHideSplash();
  }, [maybeHideSplash]);

  const handleLogoSettled = useCallback(() => {
    splashLogoSettled.current = true;
    maybeHideSplash();
  }, [maybeHideSplash]);

  const openRootPage = useCallback((target: RootPage) => {
    setRoutes((current) => current.length === 1 && current[0]?.name === target ? current : [{ name: target }]);
  }, []);

  const receiveDeepLink = useCallback((url: string | null | undefined) => {
    if (!url) return;
    const previous = lastDeepLink.current;
    if (previous && previous.url === url && Date.now() - previous.at < 3_000) return;
    lastDeepLink.current = { url, at: Date.now() };
    const target = parseDeepLink(url);
    if (!target) return;
    if (sessionRef.current === "signed-in") openRootPage(target);
    else pendingDeepLink.current = target;
  }, [openRootPage]);

  const push = (next: Route) => setRoutes((current) => [...current, next]);
  const back = useCallback(
    () => setRoutes((current) => (current.length > 1 ? current.slice(0, -1) : current)),
    [],
  );
  const backToProject = useCallback(() => setRoutes((current) => {
    for (let index = current.length - 1; index >= 0; index -= 1) {
      if (current[index]?.name === "project") return current.slice(0, index + 1);
    }
    return current;
  }), []);
  const resetToLogin = useCallback((message: string) => {
    pendingDeepLink.current = null;
    lastDeepLink.current = null;
    setRoutes([{ name: "projects" }]);
    setSettingsQuery("");
    setAuthMode("login");
    setNotice(message);
    setSession("signed-out");
  }, []);

  const settingsStackOpen = routes.some((item) => item.name.startsWith("settings"));
  useEffect(() => {
    if (session !== "signed-in" || !settingsStackOpen) setSettingsQuery("");
  }, [session, settingsStackOpen]);

  useEffect(() => onSessionExpired(() => resetToLogin("会话已失效，请重新登录。")), [resetToLogin]);

  // The tab badge belongs to the signed-in frame only.
  useEffect(() => {
    if (session !== "signed-in") setUnread(0);
  }, [session]);

  const bootstrap = useCallback(async () => {
    setSession("loading");
    try {
      const result = await restoreSession();
      if (result === null) return;
      if (result === "offline" && currentQueueOwner()) {
        setSession("signed-in");
        return;
      }
      if (result === "offline") setNotice("无法连接服务器，离线队列已暂停。请联网验证当前账户后重试。");
      setSession(result);
    } catch {
      setNotice("无法访问设备的安全存储。请检查系统设置后重试。");
      setSession("offline");
    }
  }, []);

  useEffect(() => {
    void bootstrap().finally(() => {
      // The mount restore is the only one allowed to own the native splash.
      if (Platform.OS === "android") setStartupPending(false);
      else hideSplash();
    });
  }, [bootstrap, hideSplash]);

  // The first restore has settled, so its destination view is committed. A same-size
  // frame never fires onLayout again, so this signal releases the native splash too.
  useEffect(() => {
    if (Platform.OS !== "android" || startupPending) return;
    splashDestinationCommitted.current = true;
    maybeHideSplash();
  }, [maybeHideSplash, startupPending]);

  // A broken secure store or a stalled native call must never trap the splash.
  useEffect(() => {
    const timer = setTimeout(hideSplash, SPLASH_TIMEOUT_MS);
    return () => clearTimeout(timer);
  }, [hideSplash]);

  useEffect(() => {
    let active = true;
    void Linking.getInitialURL()
      .then((url) => { if (active) receiveDeepLink(url); })
      .catch(() => undefined);
    const subscription = Linking.addEventListener("url", ({ url }) => receiveDeepLink(url));
    return () => {
      active = false;
      subscription.remove();
    };
  }, [receiveDeepLink]);

  // A link that arrived while signed out is consumed exactly once after login.
  useEffect(() => {
    if (session !== "signed-in") return;
    const target = pendingDeepLink.current;
    if (!target) return;
    pendingDeepLink.current = null;
    openRootPage(target);
  }, [openRootPage, session]);

  // Renew shortly before expiry, or end the session once the credential has expired.
  useEffect(() => {
    if (session !== "signed-in") return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const schedule = () => {
      const token = client.getToken();
      const expiry = token ? sessionExpiry(token) : null;
      if (expiry === null) return;
      const remaining = expiry - Date.now();
      const delay = Math.min(MAX_WAIT_MS, Math.max(0, remaining > 60_000 ? remaining - 60_000 : 0));
      timer = setTimeout(() => {
        timer = null;
        void tick();
      }, delay);
    };

    const tick = async () => {
      if (cancelled) return;
      let result: RestoredSession;
      try {
        result = await restoreSession();
      } catch {
        result = "offline";
      }
      if (cancelled || result === null) return;
      if (result === "signed-out") {
        resetToLogin("会话已失效，请重新登录。");
        return;
      }
      if (result === "signed-in") {
        setRevision((value) => value + 1);
        return;
      }
      const token = client.getToken();
      const expiry = token ? sessionExpiry(token) : null;
      if (expiry !== null && expiry <= Date.now()) {
        await discardSession().catch(() => undefined);
        if (!cancelled) resetToLogin("会话已过期，请重新登录。");
        return;
      }
      const retryIn = expiry === null ? RETRY_AFTER_MS : Math.min(RETRY_AFTER_MS, Math.max(0, expiry - Date.now()));
      timer = setTimeout(() => {
        timer = null;
        void tick();
      }, retryIn);
    };

    schedule();
    return () => {
      cancelled = true;
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
    };
  }, [resetToLogin, revision, session]);

  // Returning to the app revalidates silently; a rejected session returns to login.
  useEffect(() => {
    if (session !== "signed-in") return;
    let active = true;
    const subscription = AppState.addEventListener("change", (state) => {
      if (state !== "active") return;
      void restoreSession()
        .then((result) => {
          if (!active) return;
          if (result === "signed-out") resetToLogin("会话已失效，请重新登录。");
          else if (result === "signed-in") setRevision((value) => value + 1);
        })
        .catch(() => undefined);
    });
    return () => {
      active = false;
      subscription.remove();
    };
  }, [resetToLogin, session]);

  useEffect(() => {
    const subscription = BackHandler.addEventListener("hardwareBackPress", () => {
      if (routes.length > 1 && (session === "signed-in" || session === "signed-out" || session === "offline")) {
        const top = routes[routes.length - 1];
        const projectBelow = routes.some((item) => item.name === "project");
        if (session === "signed-in" && projectBelow && (top?.name === "settings" || top?.name === "notifications")) {
          backToProject();
        } else {
          back();
        }
        return true;
      }
      if (session === "signed-out" && authMode !== "login") {
        setAuthMode("login");
        return true;
      }
      return false;
    });
    return () => subscription.remove();
  }, [authMode, back, backToProject, routes, session]);

  useEffect(() => {
    if (session !== "signed-in") return;
    AccessibilityInfo.announceForAccessibility(routeTitle(route));
  }, [route, session]);

  async function signOut() {
    setSession("loading");
    const { revoked, cleared } = await clearSession();
    if (!cleared) {
      setNotice("无法清除设备上的登录信息。请检查系统安全存储设置后重试。");
      setSession("offline");
      return;
    }
    resetToLogin(
      revoked
        ? "已安全退出登录。"
        : "已在本地退出，但无法确认服务器已撤销会话。请联网后重新登录并退出，或联系管理员。",
    );
  }

  async function forgetLocalSession() {
    try {
      await discardSession();
      resetToLogin("本地登录信息已清除，请重新登录。");
    } catch {
      setNotice("无法访问设备的安全存储，无法清除登录信息。");
    }
  }

  let content;
  if (session === "loading") {
    content = Platform.OS === "android" && startupPending
      ? <StartupSplash animate={splashAnimate} onLogoSettled={handleLogoSettled} />
      : (
        <Screen title="正在恢复会话">
          <Busy label="请稍候…" />
        </Screen>
      );
  } else if (session === "offline") {
    content = (
      <OfflineSession
        notice={notice}
        onForget={() => void forgetLocalSession()}
        onRetry={() => void bootstrap()}
      />
    );
  } else if (session === "signed-out") {
    content = (
      <LoginScreen
        mode={authMode}
        onModeChange={setAuthMode}
        notice={notice}
        onSignedIn={() => {
          setNotice("");
          setRoutes([{ name: "projects" }]);
          setSession("signed-in");
        }}
      />
    );
  } else {
    const project = [...routes].reverse().find((item): item is Extract<Route, { name: "project" }> => item.name === "project");
    const job = [...routes].reverse().find((item): item is Extract<Route, { name: "job" }> => item.name === "job");
    const rootRoute = [...routes].reverse().find((item) =>
      item.name === "projects" || item.name === "new-project" || item.name === "claim-invite" || item.name === "notifications");
    const rootPage = (rootRoute?.name ?? null) as RootPage | null;
    // Covered pages keep their last visible route so the parallax shows real
    // content instead of a blank stage while the next page slides in.
    const projectRoute = [...routes].reverse().find((item) =>
      item.name === "project" || item.name === "configure" || item.name === "project-management");
    const jobRoute = [...routes].reverse().find((item) =>
      item.name === "job" || item.name === "job-logs" || item.name === "result" || item.name === "downloads" || item.name === "shares");
    const projectPage = projectRoute?.name === "project" || projectRoute?.name === "configure" || projectRoute?.name === "project-management"
      ? projectRoute.name
      : null;
    const projectManagementSection = projectRoute?.name === "project-management" ? projectRoute.section : undefined;
    const jobPage = jobRoute?.name === "job"
      ? jobRoute.entry
      : jobRoute?.name === "job-logs" || jobRoute?.name === "result" || jobRoute?.name === "downloads" || jobRoute?.name === "shares"
        ? jobRoute.name
        : null;
    const previousRoute = routes[routes.length - 2];
    const projectBackLabel = previousRoute?.name === "notifications" ? "返回通知" : "返回项目列表";
    const settingsBackLabel = project ? "返回项目" : "返回";
    const viewerBackLabel = previousRoute?.name === "result" ? "返回结果" : previousRoute?.name === "downloads" ? "返回下载" : "返回任务";
    const jobBackLabel = previousRoute === undefined
      ? "返回"
      : previousRoute.name === "job"
        ? "返回任务"
        : previousRoute.name === "result"
          ? "返回结果"
          : previousRoute.name === "project"
            ? job?.entry === "result" ? "返回结果" : "返回项目"
            : previousRoute.name === "notifications" ? "返回通知" : "返回";

    const topIndex = routes.length - 1;
    const projectRouteIndex = project
      ? lastIndexWhere(routes, (item) => item.name === "project" || item.name === "configure" || item.name === "project-management")
      : -1;
    const jobRouteIndex = job
      ? lastIndexWhere(routes, (item) => item.name === "job" || item.name === "job-logs" || item.name === "result" || item.name === "downloads" || item.name === "shares")
      : -1;
    const settingsRootIndex = lastIndexWhere(routes, (item) => item.name === "settings");
    const accountIndex = lastIndexWhere(routes, (item) => item.name === "settings-account");
    const passwordIndex = lastIndexWhere(routes, (item) => item.name === "settings-password");
    const notificationSettingsIndex = lastIndexWhere(routes, (item) => item.name === "settings-notifications");
    const appearanceIndex = lastIndexWhere(routes, (item) => item.name === "settings-appearance");
    const legalIndex = lastIndexWhere(routes, (item) => item.name === "settings-legal");
    const legalDocumentIndex = lastIndexWhere(routes, (item) => item.name === "settings-legal-document");
    const adminIndex = lastIndexWhere(routes, (item) => item.name === "admin");
    const viewerIndex = lastIndexWhere(routes, (item) => item.name === "viewer");
    const projectsPresent = rootPage !== null;
    const projectsDepth = lastIndexWhere(routes, (item) =>
      item.name === "projects" || item.name === "new-project" || item.name === "claim-invite" || item.name === "notifications");
    const topDepth = Math.max(
      projectsPresent ? projectsDepth : -1,
      projectRouteIndex,
      jobRouteIndex,
      settingsRootIndex,
      accountIndex,
      passwordIndex,
      notificationSettingsIndex,
      appearanceIndex,
      legalIndex,
      legalDocumentIndex,
      adminIndex,
      viewerIndex,
    );

    const signature = routes.map(routeIdentity).join(">");
    if (navState.current.signature !== signature) {
      navState.current = {
        signature,
        depth: topDepth,
        transition: topDepth > navState.current.depth ? "push" : topDepth < navState.current.depth ? "pop" : "replace",
      };
    }
    const transition = navState.current.transition;

    const selectRootTab = (next: string) => {
      setSettingsQuery("");
      if (next === "projects") {
        if (routes.some((item) => item.name === "project")) backToProject();
        else setRoutes([{ name: "projects" }]);
        return;
      }
      if (next === "notifications") {
        setRoutes([{ name: "projects" }, { name: "notifications" }]);
        return;
      }
      if (next === "settings") setRoutes([{ name: "projects" }, { name: "settings" }]);
    };
    const rootTabValue = route.name === "projects" || route.name === "notifications" || route.name === "settings" ? route.name : null;
    const tabItems: TabBarItem[] = [
      { value: "projects", label: "项目列表" },
      { value: "notifications", label: "通知", badge: unread },
      { value: "settings", label: "设置" },
    ];
    const tabBar = <TabBar items={tabItems} onChange={selectRootTab} value={rootTabValue} />;
    const tabBarVisible = rootTabValue !== null && !(route.name === "notifications" && notificationDetailOpen);

    content = <View style={{ flex: 1 }}>
      <StackHost topDepth={topDepth} transition={transition}>
        <Layer depth={projectsDepth} keepMounted present={projectsPresent}>
          <ProjectsScreen
            onBack={back}
            onDetailChange={setNotificationDetailOpen}
            onJob={(id) => push({ name: "job", id, entry: "job" })}
            onNavigate={(name) => name === "projects" ? setRoutes([{ name: "projects" }]) : push({ name })}
            onOpen={(item) => setRoutes((current) => [...(current.at(-1)?.name === "new-project" ? current.slice(0, -1) : current), { name: "project", id: item.id, label: item.name }])}
            onReturnToProject={backToProject}
            onSettings={() => push({ name: "settings" })}
            onUnreadChange={setUnread}
            page={rootPage}
            returnToProject={Boolean(project)}
          />
        </Layer>
      <Layer depth={projectRouteIndex >= 0 ? projectRouteIndex : 0} onBack={back} present={project !== undefined}>
        {project ? <ProjectScreen
          key={project.id}
          backLabel={projectBackLabel}
          draft={project.draft}
          managementSection={projectManagementSection}
          materialsRequest={materialsRequest}
          onBack={back}
          onConfigure={() => push({ name: "configure" })}
          onJob={(id, draft, entry) => setRoutes((current) => {
            const index = current.findIndex((item) => item.name === "project" && item.id === project.id);
            if (index < 0) return current;
            const parent = current[index];
            if (parent.name !== "project") return current;
            return [...current.slice(0, index), { ...parent, draft }, { name: "job", id, entry }];
          })}
          onManagement={(section) => push({ name: "project-management", section })}
          onNavigateRoot={(name) => name === "projects" ? setRoutes([{ name: "projects" }]) : push({ name })}
          page={projectPage}
          project={{ id: project.id, name: project.label }}
        /> : null}
      </Layer>
      <Layer depth={jobRouteIndex >= 0 ? jobRouteIndex : 0} onBack={back} present={job !== undefined}>
        {job ? <JobScreen
          key={job.id}
          backLabel={jobBackLabel}
          jobId={job.id}
          onBack={back}
          onNavigate={(name) => push({ name })}
          onOpenScene={(reconstructionId) => push({ name: "viewer", reconstructionId })}
          onReplaceAssets={(item) => {
            setMaterialsRequest((value) => value + 1);
            setRoutes((current) => {
              const index = current.findIndex((entry) => entry.name === "project" && entry.id === item.id);
              return index >= 0 ? current.slice(0, index + 1) : [...current.slice(0, 1), { name: "project", id: item.id, label: item.name }];
            });
          }}
          page={jobPage}
        /> : null}
      </Layer>
      <Layer
        depth={settingsRootIndex >= 0 ? settingsRootIndex : 0}
        onBack={project ? backToProject : undefined}
        present={settingsRootIndex >= 0}
      >
        {settingsRootIndex >= 0 ? <SettingsScreen
          backLabel={settingsBackLabel}
          onAdmin={() => push({ name: "admin" })}
          onBack={project ? backToProject : undefined}
          onOpen={(page, section) => page === "appearance"
            ? push({ name: "settings-appearance", section })
            : push({ name: SETTINGS_ROUTES[page] })}
          onQueryChange={setSettingsQuery}
          query={settingsQuery}
        /> : null}
      </Layer>
      <Layer depth={accountIndex >= 0 ? accountIndex : 0} onBack={back} present={accountIndex >= 0}>
        {route.name === "settings-account" ? <AccountSettingsScreen
          backLabel="返回设置"
          onBack={back}
          onChangePassword={() => push({ name: "settings-password" })}
          onSignOut={() => void signOut()}
        /> : null}
      </Layer>
      <Layer depth={passwordIndex >= 0 ? passwordIndex : 0} onBack={back} present={passwordIndex >= 0}>
        {route.name === "settings-password" ? <PasswordSettingsScreen backLabel="返回账户与安全" onBack={back} /> : null}
      </Layer>
      <Layer depth={notificationSettingsIndex >= 0 ? notificationSettingsIndex : 0} onBack={back} present={notificationSettingsIndex >= 0}>
        {route.name === "settings-notifications" ? <NotificationSettingsScreen backLabel="返回设置" onBack={back} /> : null}
      </Layer>
      <Layer depth={appearanceIndex >= 0 ? appearanceIndex : 0} onBack={back} present={appearanceIndex >= 0}>
        {route.name === "settings-appearance" ? <AppearanceScreen backLabel="返回设置" onBack={back} section={route.section} /> : null}
      </Layer>
      <Layer depth={legalIndex >= 0 ? legalIndex : 0} onBack={back} present={legalIndex >= 0}>
        {route.name === "settings-legal" ? <LegalScreen
          backLabel="返回设置"
          onBack={back}
          onOpen={(documentId) => push({ name: "settings-legal-document", documentId })}
        /> : null}
      </Layer>
      <Layer depth={legalDocumentIndex >= 0 ? legalDocumentIndex : 0} onBack={back} present={legalDocumentIndex >= 0}>
        {route.name === "settings-legal-document" ? <LegalDocumentScreen
          backLabel="返回协议与许可"
          documentId={route.documentId}
          onBack={back}
        /> : null}
      </Layer>
      <Layer depth={adminIndex >= 0 ? adminIndex : 0} onBack={back} present={adminIndex >= 0}>
        {route.name === "admin" ? <AdminScreen onBack={back} /> : null}
      </Layer>
      <Layer depth={viewerIndex >= 0 ? viewerIndex : 0} onBack={back} present={viewerIndex >= 0}>
        {route.name === "viewer" ? <ViewerScreen backLabel={viewerBackLabel} onBack={back} reconstructionId={route.reconstructionId} /> : null}
      </Layer>
      </StackHost>
      {tabBarVisible ? tabBar : null}
    </View>;
  }

  return (
    <AppearanceProvider active={session === "signed-in"}>
      <AppearanceFrame auth={session === "signed-out"} onLayout={handleFrameLayout}>
        <ConfirmProvider>
          {content}
        </ConfirmProvider>
      </AppearanceFrame>
    </AppearanceProvider>
  );
}

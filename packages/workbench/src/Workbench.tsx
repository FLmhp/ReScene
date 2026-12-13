"use client";

import { ResceneApiError, explainError, type JobEvent, type ResceneClient } from "@rescene/api-client";
import { ANNOUNCEMENT_LEVEL_LABELS, ASSET_STATUS_LABELS, JOB_STATUS_LABELS, NOTIFICATION_KIND_LABELS, QUICK_ACTION_COPY, RECONSTRUCTION_PROFILES, canRetryJob, formatDateTime, jobErrorHint, projectLibraryPage, queuedJobHint, reconcileWorkspaceSelection, selectWorkspaceAssets, selectionBytes, stageLabel, stageStatusLabel, type QuickActionDestination } from "@rescene/schemas";
import type {
  AppNotification,
  Artifact,
  Asset,
  AuditEntry,
  EffectiveRole,
  Job,
  JobLog,
  JobStage,
  MemberRole,
  NotificationKind,
  Profile,
  ProjectSummary,
  ProjectWorkspace,
  ProjectInvitation,
  ProjectMember,
  ShareSummary,
  User,
  WorkerStatus,
} from "@rescene/schemas";
import { inspectMedia, MediaPreflightError, newIdempotencyKey, SAMPLE_SIDE, summarizeMediaWarnings, type UploadAdapter } from "@rescene/uploader";
import { animate } from "motion";
import { type ComponentType, type FormEvent, type ReactNode, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { COLORWAY_STORAGE_KEY, DISPLAY_STORAGE_KEY, SPRING, THEME_STORAGE_KEY, applyDisplayToRoot, displayPreferences, themePreference, toMotionSpring } from "@rescene/design-tokens";
import {
  ASSET_FILTERS, ASSET_PREFS_KEY, ASSET_SORTS, ASSET_VIEWS, PROJECT_FILTERS, PROJECT_PREFS_KEY, PROJECT_SORTS,
  PROJECT_VIEWS, arrangeAssets, arrangeProjects, collectionSummary, defaultDirection, parseAssetPrefs, parseProjectPrefs,
  type AssetFilter, type AssetSortKey, type AssetView, type ProjectFilter, type ProjectSortKey, type ProjectView,
} from "@rescene/schemas";
import { QuickActions, type QuickActionChoice } from "./QuickActions";

import { AdminConsole } from "./AdminConsole";
import { BrandMark } from "./BrandMark";
import { ConfirmProvider, useConfirm } from "./ConfirmSheet";
import { motionEnabled, useSpringBinding, useSpringValue, Transition, useDragDismiss } from "./motion";
import { SettingsView, type SettingsCategory } from "./SettingsView";
import type { AppearanceSelection } from "./ThemeControl";
import { AssetPreview } from "./AssetPreview";
import { CollectionToolbar } from "./CollectionToolbar";
import { ImageEditPanel } from "./ImageEditPanel";
import { ProjectCard, ProjectTable } from "./ProjectCard";
import { StartupSplash } from "./StartupSplash";

export type KeyValueStore = { get(key: string): string | null; set(key: string, value: string): void; remove(key: string): void };
export type WorkbenchViewerProps = { src: string; artifactKind?: string; reconstructionId?: string; sha256?: string; size?: number; keyboardControls?: boolean; onStatus?: (status: "loading" | "ready" | "error", detail?: string) => void; onRetry?: () => void };
export type WorkbenchProps = { client: ResceneClient; uploader: UploadAdapter; viewer: ComponentType<WorkbenchViewerProps>; tokenStore: KeyValueStore; webBaseUrl: string; platform: "web" | "desktop"; appVersion: string };

const TOKEN_KEY = "rescene-token";
const PROJECT_KEY = "rescene-project";
const JOB_KEY = "rescene-job";
const ACTIVE: Record<string, boolean> = { QUEUED: true, LEASED: true, RUNNING: true };
const TERMINAL_JOB = new Set(["SUCCEEDED", "FAILED", "CANCELLED"]);
const SELECTION_PREFIX = "rescene-selection:";

function storedSelection(projectId: string): Asset[] {
  try {
    const raw = sessionStorage.getItem(SELECTION_PREFIX + projectId);
    const parsed: unknown = raw ? JSON.parse(raw) : null;
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((item): item is Asset => Boolean(item) && typeof item === "object"
      && typeof item.id === "string" && typeof item.filename === "string"
      && typeof item.size === "number" && typeof item.status === "string");
  } catch { return []; }
}

function persistSelection(projectId: string, items: Asset[]): void {
  try {
    if (items.length) sessionStorage.setItem(SELECTION_PREFIX + projectId, JSON.stringify(items));
    else sessionStorage.removeItem(SELECTION_PREFIX + projectId);
  } catch { /* Storage can be unavailable; selection still works in memory. */ }
}

function clearStoredSelections(): void {
  try {
    for (let index = sessionStorage.length - 1; index >= 0; index -= 1) {
      const key = sessionStorage.key(index);
      if (key?.startsWith(SELECTION_PREFIX)) sessionStorage.removeItem(key);
    }
  } catch { /* ignore */ }
}

/** A newer snapshot wins, but a late queue row may never rewind a terminal outcome. */
function preferredJob(live: Job | undefined, snapshot: Job | undefined): Job | undefined {
  if (!live) return snapshot;
  if (!snapshot || snapshot.id !== live.id) return live;
  const liveTerminal = TERMINAL_JOB.has(live.status);
  const snapshotTerminal = TERMINAL_JOB.has(snapshot.status);
  if (liveTerminal !== snapshotTerminal) return liveTerminal ? live : snapshot;
  return Date.parse(snapshot.updated_at) > Date.parse(live.updated_at) ? snapshot : live;
}
const PROFILES: Profile[] = ["fast", "balanced", "quality"];
const ANONYMOUS_APPEARANCE: AppearanceSelection = { preference: "system", display: displayPreferences(null) };
const useBrowserLayoutEffect = typeof window === "undefined" ? useEffect : useLayoutEffect;

/** Device preferences may only be read once a real session has been verified. */
function storedAppearance(): AppearanceSelection {
  try {
    return {
      preference: themePreference(localStorage.getItem(THEME_STORAGE_KEY)),
      display: displayPreferences(localStorage.getItem(DISPLAY_STORAGE_KEY), localStorage.getItem(COLORWAY_STORAGE_KEY)),
    };
  } catch {
    return ANONYMOUS_APPEARANCE;
  }
}

function storedProjectPrefs() {
  try {
    return parseProjectPrefs(typeof localStorage === "undefined" ? null : localStorage.getItem(PROJECT_PREFS_KEY));
  } catch {
    return parseProjectPrefs(null);
  }
}

function storedAssetPrefs() {
  try {
    return parseAssetPrefs(typeof localStorage === "undefined" ? null : localStorage.getItem(ASSET_PREFS_KEY));
  } catch {
    return parseAssetPrefs(null);
  }
}

function saveCollectionPrefs(key: string, value: unknown): void {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Storage can be unavailable; the chosen view still applies to this session.
  }
}

function useSystemDark(): boolean {
  const [dark, setDark] = useState(() => typeof window !== "undefined"
    && typeof window.matchMedia === "function"
    && window.matchMedia("(prefers-color-scheme: dark)").matches);
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const query = window.matchMedia("(prefers-color-scheme: dark)");
    const update = (event?: MediaQueryListEvent) => setDark(event ? event.matches : query.matches);
    update();
    if (typeof query.addEventListener === "function") query.addEventListener("change", update);
    else if (typeof query.addListener === "function") query.addListener(update);
    return () => {
      if (typeof query.removeEventListener === "function") query.removeEventListener("change", update);
      else if (typeof query.removeListener === "function") query.removeListener(update);
    };
  }, []);
  return dark;
}

type AuthMode = "login" | "code" | "reset" | "register";
type CodeFeedback = { tone: "accepted"; purpose: "login" | "reset"; email: string } | { tone: "failed"; purpose: "login" | "reset"; email: string; message: string };
const AUTH_TITLES: Record<AuthMode, string> = { login: "登录", code: "验证码登录", reset: "重置密码", register: "创建账号" };
const AUTH_DESCRIPTIONS: Record<AuthMode, string> = {
  login: "登录后可查看项目和重建结果。",
  code: "使用邮箱收到的 6 位验证码登录。",
  reset: "验证邮箱后设置新密码。",
  register: "此邮箱用于登录和找回密码。",
};
const EMAIL_PATTERN = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const PANES = [
  { key: "materials", label: "素材" },
  { key: "tasks", label: "任务" },
  { key: "results", label: "结果" },
  { key: "members", label: "成员" },
  { key: "settings", label: "项目设置" },
] as const;
const NOTIFY_PAGE_SIZE = 20;
type UploadItem = { name: string; progress: number; status: string; file?: File; projectId?: string; retryable?: boolean };
type UploadBatch = { items: UploadItem[]; busy: boolean };
type ImageEditScope = { id: number; projectId: string; userId: string };
type ImageEditSession = ImageEditScope & { files: File[] };
const WRITABLE_ROLES: Record<EffectiveRole, boolean> = { owner: true, admin: true, member: true, viewer: false };

function writableWorkspace(workspace: ProjectWorkspace | null, projectId: string): boolean {
  return Boolean(workspace && workspace.id === projectId && WRITABLE_ROLES[workspace.effective_role]);
}
type TimelineRow = { key: string; jobId: string; stage: string; status: string; progress: number; message?: string | null; metrics: Record<string, unknown> };
type RefreshFailure = { message: string; at: number };

/** Dedupe replayed stage events by their full content so same-stage reruns stay visible. */
function stageSignature(row: Pick<TimelineRow, "stage" | "status" | "progress" | "message" | "metrics">): string {
  const metrics = Object.keys(row.metrics).sort().map((key) => [key, row.metrics[key]]);
  return JSON.stringify([row.stage, row.status, row.progress, row.message ?? null, metrics]);
}

function formatClock(value: number): string {
  return new Date(value).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
type SharePreset = "never" | "1d" | "7d" | "30d";
type NotifyFilter = "unread" | "all";
type NotifyKindFilter = "all" | NotificationKind;
type LogLevel = "" | "debug" | "info" | "warning" | "error";
const NOTIFY_KIND_OPTIONS: { key: NotifyKindFilter; label: string }[] = [
  { key: "all", label: "所有类型" },
  { key: "announcement", label: NOTIFICATION_KIND_LABELS.announcement },
  { key: "job.succeeded", label: NOTIFICATION_KIND_LABELS["job.succeeded"] },
  { key: "job.failed", label: NOTIFICATION_KIND_LABELS["job.failed"] },
];
const SHARE_PRESETS: { value: SharePreset; label: string; ms: number | null }[] = [
  { value: "never", label: "永久", ms: null },
  { value: "1d", label: "1 天", ms: 86_400_000 },
  { value: "7d", label: "7 天", ms: 604_800_000 },
  { value: "30d", label: "30 天", ms: 2_592_000_000 },
];
const ROLE_LABELS: Record<EffectiveRole, string> = {
  owner: "所有者",
  admin: "管理员",
  member: "成员",
  viewer: "只读",
};
const NO_PROJECTS: readonly ProjectSummary[] = [];
const ASSET_COLUMNS: readonly { key: AssetSortKey; label: string; numeric?: boolean }[] = [
  { key: "name", label: "文件名" },
  { key: "size", label: "大小", numeric: true },
  { key: "status", label: "状态" },
];
const PAGE_LABELS: Record<Exclude<typeof PAGE_KEYS[number], "">, string> = {
  "new-project": "新建项目",
  "claim-invite": "领取邀请",
  configure: "配置重建",
  job: "任务详情",
  "job-logs": "运行日志",
  result: "成果详情",
  downloads: "下载与校验",
  shares: "分享管理",
  "project-management": "项目管理",
};
const PAGE_KEYS = ["", "new-project", "claim-invite", "configure", "job", "job-logs", "result", "downloads", "shares", "project-management"] as const;

function NavIcon({ name }: { name: "projects" | "bell" | "settings" | "shield" | "collapse" | "expand" }) {
  const shared = { width: 18, height: 18, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", strokeWidth: 1.75, strokeLinecap: "round" as const, strokeLinejoin: "round" as const, "aria-hidden": true };
  if (name === "projects") return <svg {...shared}><rect x="3" y="3" width="7" height="7" rx="1.5" /><rect x="14" y="3" width="7" height="7" rx="1.5" /><rect x="3" y="14" width="7" height="7" rx="1.5" /><rect x="14" y="14" width="7" height="7" rx="1.5" /></svg>;
  if (name === "bell") return <svg {...shared}><path d="M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" /><path d="M13.7 21a2 2 0 0 1-3.4 0" /></svg>;
  if (name === "settings") return <svg {...shared}><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.6 1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1A1.7 1.7 0 0 0 4.6 9a1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z" /></svg>;
  if (name === "shield") return <svg {...shared}><path d="M12 3 4.5 6v5c0 4.5 3.2 8.2 7.5 10 4.3-1.8 7.5-5.5 7.5-10V6z" /><path d="m9 12 2 2 4-4" /></svg>;
  return <svg {...shared}><rect x="3" y="3" width="18" height="18" rx="3" /><path d="M9 3v18" />{name === "collapse" ? <path d="m15 9-3 3 3 3" /> : <path d="m13 9 3 3-3 3" />}</svg>;
}

function EyeIcon({ off }: { off: boolean }) {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="butt" strokeLinejoin="miter" strokeMiterlimit="10" aria-hidden="true">
      <path d="M1.5 12C5 6.5 8.5 5.5 12 5.5S19 6.5 22.5 12C19 17.5 15.5 18.5 12 18.5S5 17.5 1.5 12Z" />
      <circle cx="12" cy="12" r="3" />
      {off ? <path d="M3.5 3.5 20.5 20.5" /> : null}
    </svg>
  );
}

export function Workbench(props: WorkbenchProps) {
  return (
    <ConfirmProvider>
      <WorkbenchShell {...props} />
    </ConfirmProvider>
  );
}

function WorkbenchShell({ client, uploader, viewer: Viewer, tokenStore, webBaseUrl, platform, appVersion }: WorkbenchProps) {
  const confirm = useConfirm();
  const [token, setToken] = useState(client.getToken() ?? "");
  const [sessionReady, setSessionReady] = useState(false);
  const [me, setMe] = useState<User | null>(null);
  const [sessionAppearance, setSessionAppearance] = useState<{ token: string; userId: string; value: AppearanceSelection } | null>(null);
  const systemDark = useSystemDark();
  const appearanceVerified = Boolean(sessionAppearance && token !== ""
    && sessionAppearance.token === token && sessionAppearance.userId === me?.id);
  const effectiveAppearance = appearanceVerified && sessionAppearance ? sessionAppearance.value : ANONYMOUS_APPEARANCE;
  const effectiveDark = effectiveAppearance.preference === "dark"
    || (effectiveAppearance.preference === "system" && systemDark);
  // Runs before paint so a signed-out render never shows the previous session's palette.
  useBrowserLayoutEffect(() => {
    const root = document.documentElement;
    root.dataset.appearanceOwner = "workbench";
    return () => { delete root.dataset.appearanceOwner; };
  }, []);
  useBrowserLayoutEffect(() => {
    const root = document.documentElement;
    root.dataset.themePreference = effectiveAppearance.preference;
    applyDisplayToRoot(root, effectiveDark, effectiveAppearance.display);
  }, [effectiveAppearance, effectiveDark]);
  const [projectLibrary, setProjectLibrary] = useState<{ owner: string; items: ProjectSummary[] } | null>(null);
  const visibleLibrary = appearanceVerified && projectLibrary?.owner === me?.id ? projectLibrary : null;
  const projects = visibleLibrary?.items ?? NO_PROJECTS;
  const [selected, setSelected] = useState("");
  const [selectedJob, setSelectedJob] = useState("");
  const [detail, setDetail] = useState<ProjectWorkspace | null>(null);
  const [assetPages, setAssetPages] = useState([""]);
  const [jobPages, setJobPages] = useState([""]);
  // `refresh` reads the committed stacks through refs: a page change already
  // triggers an explicit refresh, so keeping them in its dependency list only
  // re-armed the 15s timer and sent a second, identical workspace request.
  const assetPagesRef = useRef(assetPages);
  assetPagesRef.current = assetPages;
  const jobPagesRef = useRef(jobPages);
  jobPagesRef.current = jobPages;
  const pendingPage = useRef<{ kind: "assets" | "jobs"; stack: string[]; projectId: string } | null>(null);
  const [pageRequest, setPageRequest] = useState<{ kind: "assets" | "jobs"; stack: string[]; projectId: string } | null>(null);
  const [failedPage, setFailedPage] = useState<{ kind: "assets" | "jobs"; stack: string[]; projectId: string } | null>(null);
  const [pane, setPane] = useState<(typeof PANES)[number]["key"]>("materials");
  const workspaceRequest = useRef(0);
  const [members, setMembers] = useState<ProjectMember[]>([]);
  const [sharesState, setSharesState] = useState<{ reconstructionId: string; items: ShareSummary[] }>({ reconstructionId: "", items: [] });
  const shareRequest = useRef(0);
  const [search, setSearch] = useState("");
  const [projectFilter, setProjectFilter] = useState<ProjectFilter>("all");
  const [projectPrefs, setProjectPrefs] = useState(() => parseProjectPrefs(null));
  const [profile, setProfile] = useState<Profile>("balanced");
  const [selectedAssets, setSelectedAssets] = useState<Asset[]>([]);
  const [assetQuery, setAssetQuery] = useState("");
  const [assetFilter, setAssetFilter] = useState<AssetFilter>("all");
  const [assetPrefs, setAssetPrefs] = useState(() => parseAssetPrefs(null));
  const [liveJob, setLiveJob] = useState<Job | null>(null);
  const [uploadBatches, setUploadBatches] = useState<Record<string, UploadBatch>>({});
  const uploadBatchesRef = useRef(uploadBatches);
  uploadBatchesRef.current = uploadBatches;
  const uploadAbort = useRef<AbortController | null>(null);
  const [imageEditSession, setImageEditSession] = useState<ImageEditSession | null>(null);
  const imageEditSessionRef = useRef(imageEditSession);
  imageEditSessionRef.current = imageEditSession;
  const imageEditSequence = useRef(0);
  const imageEditPicker = useRef<ImageEditScope | null>(null);
  const imageEditTriggerRef = useRef<HTMLButtonElement>(null);
  const imageEditInputRef = useRef<HTMLInputElement>(null);
  const attachImageEditInput = useCallback((input: HTMLInputElement | null) => {
    imageEditInputRef.current = input;
    if (!input) return;
    const cancel = () => { imageEditPicker.current = null; };
    input.addEventListener("cancel", cancel);
    return () => {
      input.removeEventListener("cancel", cancel);
      imageEditInputRef.current = null;
      cancel();
    };
  }, []);
  const [creating, setCreating] = useState(false);
  const createLock = useRef(false);
  const projectAttempt = useRef<{ name: string; key: string } | null>(null);
  const jobAttempt = useRef<{ signature: string; key: string } | null>(null);
  const [artifacts, setArtifacts] = useState<Artifact[]>([]);
  const [scene, setScene] = useState<{ reconstructionId: string; kind: string } | null>(null);
  const sceneDialog = useRef<HTMLDialogElement>(null);
  const sceneClosing = useRef(false);
  const [viewerStatus, setViewerStatus] = useState("");
  const [createdShare, setCreatedShare] = useState<{ reconstructionId: string; link: string; token: string } | null>(null);
  const [sharePreset, setSharePreset] = useState<SharePreset>("7d");
  const [message, setMessage] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [authMode, setAuthMode] = useState<AuthMode>("login");
  const [authIdentifier, setAuthIdentifier] = useState("");
  const [authEmail, setAuthEmail] = useState("");
  const [authPassword, setAuthPassword] = useState("");
  const [authConfirm, setAuthConfirm] = useState("");
  const [authCode, setAuthCode] = useState("");
  const [codeFeedback, setCodeFeedback] = useState<CodeFeedback | null>(null);
  const [codePending, setCodePending] = useState(false);
  const [codeCooldown, setCodeCooldown] = useState(0);
  const [libraryPage, setLibraryPage] = useState(0);
  const selectedAssetIds = useMemo(() => new Set(selectedAssets.map((asset) => asset.id)), [selectedAssets]);
  const arrangedProjects = useMemo(
    () => arrangeProjects(projects, { query: search, filter: projectFilter, sort: projectPrefs.sort, direction: projectPrefs.direction }),
    [projects, search, projectFilter, projectPrefs],
  );
  const arrangedAssets = useMemo(
    () => detail
      ? arrangeAssets(detail.assets, { query: assetQuery, filter: assetFilter, sort: assetPrefs.sort, direction: assetPrefs.direction, selected: selectedAssetIds })
      : [],
    [detail, assetQuery, assetFilter, assetPrefs, selectedAssetIds],
  );
  const library = projectLibraryPage(arrangedProjects, "", libraryPage);
  const projectView = projectPrefs.view;
  const projectSortLabel = PROJECT_SORTS.find((item) => item.id === projectPrefs.sort)?.label ?? "";
  const assetSortLabel = ASSET_SORTS.find((item) => item.id === assetPrefs.sort)?.label ?? "";
  const [page, setPage] = useState<"" | "new-project" | "claim-invite" | "configure" | "job" | "job-logs" | "result" | "downloads" | "shares" | "project-management">("");
  const [rootPage, setRootPage] = useState<"projects" | "notifications" | "settings">("projects");
  const [settingsCategory, setSettingsCategory] = useState<SettingsCategory>("account");
  const [settingsVisit, setSettingsVisit] = useState(0);
  const [resultOrigin, setResultOrigin] = useState<"job" | "results">("job");
  const [timeline, setTimeline] = useState<TimelineRow[]>([]);
  const liveEventKey = useRef(0);
  const [notifications, setNotifications] = useState<AppNotification[]>([]);
  const [invitations, setInvitations] = useState<ProjectInvitation[]>([]);
  const [issuedInvitation, setIssuedInvitation] = useState<{ projectId: string; email: string; code: string } | null>(null);
  const [issuingInvitation, setIssuingInvitation] = useState(false);
  const [acceptingInvitation, setAcceptingInvitation] = useState(false);
  const invitationContext = useRef(0);
  const [audit, setAudit] = useState<AuditEntry[]>([]);
  const [workerStatus, setWorkerStatus] = useState<WorkerStatus | null>(null);
  const online = workerStatus?.online ?? null;
  const [navigatorOnline, setNavigatorOnline] = useState(() => (typeof navigator === "undefined" ? true : navigator.onLine));
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState("");
  const [staleRefresh, setStaleRefresh] = useState<RefreshFailure | null>(null);
  const [detailFetchedAt, setDetailFetchedAt] = useState<number | null>(null);
  const [libraryError, setLibraryError] = useState("");
  const [authPending, setAuthPending] = useState(false);
  const authBusyRef = useRef(false);
  const codeBusyRef = useRef(false);
  const authEmailRef = useRef("");
  const authEmailRevisionRef = useRef(0);
  const authHeadingRef = useRef<HTMLHeadingElement>(null);
  const focusAuthHeadingRef = useRef(false);
  const [materialError, setMaterialError] = useState("");
  const assetHeadingRef = useRef<HTMLHeadingElement>(null);
  const jobHeadingRef = useRef<HTMLHeadingElement>(null);
  const [view, setView] = useState<"project" | "admin">("project");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [accountMenuOpen, setAccountMenuOpen] = useState(false);
  const [narrow, setNarrow] = useState(() => typeof window !== "undefined" && window.matchMedia("(max-width: 1024px)").matches);
  const [sceneNarrow, setSceneNarrow] = useState(() => typeof window !== "undefined" && window.matchMedia("(max-width: 900px)").matches);
  const [keyboardOpen, setKeyboardOpen] = useState(false);
  const shellRef = useRef<HTMLElement>(null);
  const tabBarRef = useRef<HTMLElement>(null);
  const asideRef = useRef<HTMLElement>(null);
  const projectHeadingRef = useRef<HTMLHeadingElement>(null);
  const sceneOrigin = useRef<{ left: number; top: number; width: number; height: number } | null>(null);
  const [quickRequest, setQuickRequest] = useState<{ token: string; owner: string; trigger: HTMLElement | null } | null>(null);
  const quickPageFocus = useRef(false);
  const quickAvailable = appearanceVerified && view !== "admin" && !scene;
  const quickOpen = Boolean(quickAvailable && quickRequest?.owner === me?.id && quickRequest?.token === token);
  const sidebarProjects = useMemo(() => {
    if (narrow) return NO_PROJECTS;
    const active = projects.find(project => project.id === selected);
    if (!active || active === projects[0]) return projects.length <= 6 ? projects : projects.slice(0, 6);
    const shortcuts = [active];
    for (const project of projects) {
      if (project !== active) shortcuts.push(project);
      if (shortcuts.length === 6) break;
    }
    return shortcuts;
  }, [narrow, projects, selected]);
  const openQuickActions = useCallback((trigger: HTMLElement | null) => {
    if (!quickAvailable || quickOpen || !me || document.fullscreenElement || document.querySelector("dialog[open]")) return false;
    setQuickRequest({ token, owner: me.id, trigger });
    return true;
  }, [me, quickAvailable, quickOpen, token]);
  const [notifyFilter, setNotifyFilter] = useState<NotifyFilter>("all");
  const [notifyKind, setNotifyKind] = useState<NotifyKindFilter>("all");
  const [notifyOffset, setNotifyOffset] = useState(0);
  const [notifyLoading, setNotifyLoading] = useState(false);
  const [notifyHasMore, setNotifyHasMore] = useState(false);
  const [notifyError, setNotifyError] = useState<{ message: string; offset: number } | null>(null);
  const [notifyItem, setNotifyItem] = useState<AppNotification | null>(null);
  const [notifyMarking, setNotifyMarking] = useState(false);
  const notifyMarkRequest = useRef(0);
  const unreadRequest = useRef(0);
  const [unreadCount, setUnreadCount] = useState<number | null>(null);
  const [logs, setLogs] = useState<JobLog[]>([]);
  const [logLevel, setLogLevel] = useState<LogLevel>("");
  const [logsLoading, setLogsLoading] = useState(false);
  const [loadingEarlierJob, setLoadingEarlierJob] = useState("");
  const [logError, setLogError] = useState<{ message: string; earlier: boolean } | null>(null);
  const [logEarlierDone, setLogEarlierDone] = useState(false);
  const pollLogs = useRef<(() => void) | null>(null);
  const logsGeneration = useRef(0);
  const earlierJob = useRef("");
  const notifyFilterRef = useRef<NotifyFilter>(notifyFilter);
  notifyFilterRef.current = notifyFilter;
  const notifyKindRef = useRef<NotifyKindFilter>(notifyKind);
  notifyKindRef.current = notifyKind;
  const notifyRequest = useRef(0);
  const notifyLoaded = useRef(false);
  const notifyOpen = useRef(false);
  const previousUnreadCount = useRef<number | null>(null);
  const selectedRef = useRef(selected);
  selectedRef.current = selected;
  const meRef = useRef(me);
  meRef.current = me;
  const selectedAssetsRef = useRef(selectedAssets);
  selectedAssetsRef.current = selectedAssets;
  useEffect(() => { setSelectedAssets(selected ? storedSelection(selected) : []); }, [selected]);
  const detailRef = useRef(detail);
  detailRef.current = detail;
  useEffect(() => {
    setIssuedInvitation(null);
    return () => { invitationContext.current += 1; };
  }, [selected, token, view]);
  useEffect(() => {
    if (!issuedInvitation) return;
    const timer = setTimeout(() => setIssuedInvitation(null), 120_000);
    return () => clearTimeout(timer);
  }, [issuedInvitation]);
  useEffect(() => {
    const update = () => setNavigatorOnline(navigator.onLine);
    window.addEventListener("online", update);
    window.addEventListener("offline", update);
    return () => {
      window.removeEventListener("online", update);
      window.removeEventListener("offline", update);
    };
  }, []);
  useEffect(() => {
    setProjectPrefs(storedProjectPrefs());
    setAssetPrefs(storedAssetPrefs());
  }, []);
  useEffect(() => {
    try {
      setSidebarCollapsed(localStorage.getItem("rescene-sidebar-collapsed") === "1");
    } catch { /* Storage can be unavailable; the wide sidebar starts expanded. */ }
  }, []);
  function toggleSidebar() {
    setSidebarCollapsed((current) => {
      const next = !current;
      try { localStorage.setItem("rescene-sidebar-collapsed", next ? "1" : "0"); } catch { /* ignore */ }
      return next;
    });
  }
  useEffect(() => {
    if (!accountMenuOpen) return;
    const close = (event: PointerEvent) => {
      if (event.target instanceof Element && !event.target.closest(".sidebar-account")) setAccountMenuOpen(false);
    };
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape") setAccountMenuOpen(false); };
    document.addEventListener("pointerdown", close);
    window.addEventListener("keydown", escape);
    return () => { document.removeEventListener("pointerdown", close); window.removeEventListener("keydown", escape); };
  }, [accountMenuOpen]);
  useEffect(() => { setAccountMenuOpen(false); }, [rootPage, selected, view]);
  useEffect(() => {
    const query = window.matchMedia("(max-width: 1024px)");
    const sync = () => setNarrow(query.matches);
    sync();
    query.addEventListener("change", sync);
    return () => query.removeEventListener("change", sync);
  }, []);
  useEffect(() => {
    const query = window.matchMedia("(max-width: 900px)");
    const sync = () => setSceneNarrow(query.matches);
    sync();
    query.addEventListener("change", sync);
    return () => query.removeEventListener("change", sync);
  }, []);
  useEffect(() => {
    const viewport = window.visualViewport;
    if (!viewport || !narrow) { setKeyboardOpen(false); return; }
    const sync = () => setKeyboardOpen(window.innerHeight - viewport.height > 120);
    sync();
    viewport.addEventListener("resize", sync);
    return () => viewport.removeEventListener("resize", sync);
  }, [narrow]);
  useEffect(() => {
    if (!quickAvailable) return;
    const onShortcut = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.repeat || event.isComposing || event.keyCode === 229
        || event.altKey || event.shiftKey || !(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "k") return;
      const active = document.activeElement;
      if (active instanceof HTMLElement && (active.isContentEditable || active.closest(
        "textarea, select, input:not([type=button]):not([type=checkbox]):not([type=radio]):not([type=submit]), [contenteditable]:not([contenteditable=false]), [role=textbox]",
      ))) return;
      if (openQuickActions(active instanceof HTMLElement && active !== document.body ? active : null)) event.preventDefault();
    };
    window.addEventListener("keydown", onShortcut);
    return () => window.removeEventListener("keydown", onShortcut);
  }, [openQuickActions, quickAvailable]);
  useEffect(() => {
    if (quickRequest && !quickOpen) setQuickRequest(null);
    if (!appearanceVerified) quickPageFocus.current = false;
  }, [appearanceVerified, quickOpen, quickRequest]);

  useEffect(() => {
    const shell = shellRef.current, bar = tabBarRef.current;
    if (!shell || !bar || typeof ResizeObserver === "undefined") return;
    const measure = () => shell.style.setProperty("--tabbar-height", `${bar.getBoundingClientRect().height}px`);
    const observer = new ResizeObserver(measure);
    observer.observe(bar); measure();
    return () => { observer.disconnect(); shell.style.removeProperty("--tabbar-height"); };
  }, [token, sessionReady]);

  const materialActionsRef = useCallback((actions: HTMLElement | null) => {
    const grid = actions?.parentElement;
    if (!actions || !grid || typeof ResizeObserver === "undefined") return;
    const inner = actions.closest<HTMLElement>(".workspace-inner");
    const measure = () => {
      const height = `${actions.getBoundingClientRect().height}px`;
      grid.style.setProperty("--material-actions-height", height);
      inner?.style.setProperty("--material-actions-height", height);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(actions);
    return () => {
      observer.disconnect();
      grid.style.removeProperty("--material-actions-height");
      inner?.style.removeProperty("--material-actions-height");
    };
  }, []);

  useEffect(() => {
    let savedToken: string | null;
    let savedProject: string | null;
    let savedJob: string | null;
    try {
      // Read the whole snapshot before applying any of it so a denied read cannot leave a partial session.
      savedToken = tokenStore.get(TOKEN_KEY);
      savedProject = tokenStore.get(PROJECT_KEY);
      savedJob = tokenStore.get(JOB_KEY);
    } catch {
      setMessage("无法读取本地会话，请允许本地存储后重新加载。");
      setSessionReady(true);
      return;
    }
    if (savedToken) {
      client.setToken(savedToken);
      setToken(savedToken);
    }
    setSelected(savedProject ?? "");
    setSelectedJob(savedJob ?? "");
    setSessionReady(true);
  }, [client, tokenStore]);
  const adoptVerifiedUser = useCallback((user: User, credential: string) => {
    setSessionAppearance((current) => ({
      token: credential,
      userId: user.id,
      // A repeated /auth/me for the same person must not discard an unsaved in-memory edit.
      value: current?.userId === user.id ? current.value : storedAppearance(),
    }));
  }, []);
  const changeAppearance = useCallback((next: AppearanceSelection) => {
    setSessionAppearance((current) => current && current.token === token && current.userId === me?.id
      ? { ...current, value: next }
      : current);
  }, [me?.id, token]);
  const expire = useCallback(() => {
    imageEditPicker.current = null;
    workspaceRequest.current += 1;
    setSessionAppearance(null);
    clearStoredSelections();
    client.setToken(null);
    tokenStore.remove(TOKEN_KEY);
    setToken("");
    setMe(null);
    pendingPage.current = null;
    setPageRequest(null);
    setFailedPage(null);
    setDetailLoading(false);
    setSelected("");
    setPage("");
    setRootPage("projects");
    setView("project");
    setSettingsCategory("account");
    setMessage("登录已过期，请重新登录。");
  }, [client, tokenStore]);
  const loadNotifications = useCallback(async (filter: NotifyFilter = notifyFilterRef.current, offset = 0, mode: "replace" | "merge" = "replace"): Promise<AppNotification[]> => {
    const request = ++notifyRequest.current;
    const credential = client.getToken();
    setNotifyLoading(true);
    setNotifyError(null);
    try {
      const kind = notifyKindRef.current === "all" ? undefined : notifyKindRef.current;
      const list = await client.listNotifications(filter === "unread", NOTIFY_PAGE_SIZE, offset, kind);
      if (request !== notifyRequest.current || client.getToken() !== credential) return list;
      setNotifications((current) => {
        if (offset === 0) {
          notifyLoaded.current = true;
          const seen = new Set(list.map((item) => item.id));
          if (mode === "replace") return [...new Map(list.map((item) => [item.id, item])).values()];
          return [...list, ...current.filter((item) => !seen.has(item.id))];
        }
        const seen = new Set(current.map((item) => item.id));
        return [...current, ...list.filter((item) => !seen.has(item.id))];
      });
      if (offset === 0 && mode === "merge") {
        // Keep the loaded pages and paging cursor; a refreshed first page must not reset them.
        setNotifyHasMore((current) => current || list.length >= NOTIFY_PAGE_SIZE);
      } else {
        setNotifyOffset(offset);
        setNotifyHasMore(list.length >= NOTIFY_PAGE_SIZE);
      }
      return list;
    } catch (error) {
      if (request !== notifyRequest.current || client.getToken() !== credential) return [];
      if (error instanceof ResceneApiError && error.status === 401) expire();
      else setNotifyError({ message: explainError(error, "无法加载通知"), offset });
      return [];
    } finally {
      if (request === notifyRequest.current) setNotifyLoading(false);
    }
  }, [client, expire]);
  const reloadNotifications = useCallback(() => {
    void loadNotifications(notifyFilterRef.current, 0, "merge");
  }, [loadNotifications]);
  const loadUnread = useCallback(async () => {
    const request = ++unreadRequest.current;
    const credential = client.getToken();
    try {
      const count = await client.notificationCount();
      if (request === unreadRequest.current && credential === client.getToken()) setUnreadCount(count);
    } catch (error) {
      // The badge falls back to the loaded page when the count endpoint is unavailable.
      if (request === unreadRequest.current && credential === client.getToken() && error instanceof ResceneApiError && error.status === 401) expire();
    }
  }, [client, expire]);
  const refresh = useCallback(async () => {
    if (!token) return;
    const credential = client.getToken();
    if (!credential) return;
    const request = ++workspaceRequest.current;
    const current = () => request === workspaceRequest.current && client.getToken() === credential;
    try {
      // A verified identity restores device appearance even if the project list later fails.
      const user = await client.getMe();
      if (!current()) return;
      setMe(user);
      adoptVerifiedUser(user, credential);
      const [list, worker] = await Promise.all([
        client.listProjectSummaries(), client.getWorkerStatus().catch((error: unknown) => {
          if (error instanceof ResceneApiError && error.status === 401) throw error;
          return null;
        }),
      ]);
      if (!current()) return;
      setProjectLibrary({ owner: user.id, items: list }); setWorkerStatus(worker); setLibraryError("");
      if (!notifyLoaded.current) void loadNotifications().catch((error: unknown) => { if (error instanceof ResceneApiError && error.status === 401) expire(); });
      void loadUnread();
      if (selected && selectedRef.current === selected && current()) {
        if (!detailRef.current) setDetailLoading(true);
        const candidate = pendingPage.current;
        try {
          const assets = candidate?.projectId === selected && candidate.kind === "assets" ? candidate.stack : assetPagesRef.current;
          const jobs = candidate?.projectId === selected && candidate.kind === "jobs" ? candidate.stack : jobPagesRef.current;
          const project = await client.getWorkspace(selected, assets[assets.length - 1], jobs[jobs.length - 1]);
          if (selectedRef.current === selected && current() && pendingPage.current === candidate) {
            if (candidate) {
              if (candidate.kind === "assets") setAssetPages(candidate.stack); else setJobPages(candidate.stack);
              pendingPage.current = null; setPageRequest(null); setFailedPage(null);
              requestAnimationFrame(() => (candidate.kind === "assets" ? assetHeadingRef : jobHeadingRef).current?.focus());
            }
            setDetail(project);
            const currentSelection = selectedAssetsRef.current.length ? selectedAssetsRef.current : storedSelection(selected);
            const nextSelection = reconcileWorkspaceSelection(currentSelection, project.assets);
            setSelectedAssets(nextSelection);
            persistSelection(selected, nextSelection);
            setDetailError("");
            setStaleRefresh(null);
            setDetailFetchedAt(Date.now());
          }
        } catch (error) {
          if (error instanceof ResceneApiError && error.status === 401) throw error;
          if (selectedRef.current === selected && current() && pendingPage.current === candidate) {
            if (candidate) { pendingPage.current = null; setPageRequest(null); setFailedPage(candidate); }
            const text = error instanceof ResceneApiError && error.status === 403
              ? "当前账号无权访问该项目。"
              : explainError(error, "无法加载项目。");
            if (error instanceof ResceneApiError && [403, 404].includes(error.status)) {
              // The restored project can belong to a previous account or be gone; return to the list.
              selectProject("");
              setMessage("上次打开的项目不可用，已返回项目列表");
            } else if (detailRef.current) {
              // Keep the last snapshot on screen, but say clearly that it is stale.
              setStaleRefresh({ message: text, at: Date.now() });
            } else {
              setDetailError(text);
            }
          }
        } finally {
          if (current()) setDetailLoading(false);
        }
      }
    } catch (error) {
      if (!current()) return;
      setWorkerStatus(null);
      setDetailLoading(false);
      if (error instanceof ResceneApiError && error.status === 401) expire();
      else {
        const text = explainError(error, "请求失败，请重试");
        setLibraryError(text);
        if (detailRef.current) setStaleRefresh({ message: text, at: Date.now() });
      }
    }
  }, [adoptVerifiedUser, client, expire, loadNotifications, loadUnread, selected, token]);
  const refreshRef = useRef(refresh);
  refreshRef.current = refresh;
  const refreshing = useRef(false);
  // Timers stay silent while the tab is hidden and catch up once when it returns.
  // The guard keeps the visibility handler and the interval from overlapping.
  const refreshIfVisible = useCallback(() => {
    if (refreshing.current) return;
    refreshing.current = true;
    const settled = () => { refreshing.current = false; };
    void refreshRef.current().then(settled, settled);
  }, []);
  useEffect(() => {
    void refresh();
    const timer = setInterval(() => { if (!document.hidden) refreshIfVisible(); }, 15000);
    const onVisibility = () => { if (!document.hidden) refreshIfVisible(); };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [refresh, refreshIfVisible]);
  useEffect(() => {
    const previous = previousUnreadCount.current;
    previousUnreadCount.current = unreadCount;
    if (!notifyOpen.current || unreadCount === null || previous === null || unreadCount <= previous) return;
    // The badge found new notifications while the panel was already open.
    reloadNotifications();
  }, [reloadNotifications, unreadCount]);
  useEffect(() => {
    if (token) return;
    notifyRequest.current += 1;
    notifyMarkRequest.current += 1;
    unreadRequest.current += 1;
    notifyLoaded.current = false;
    notifyOpen.current = false;
    previousUnreadCount.current = null;
    setNotifications([]); setUnreadCount(null); setNotifyHasMore(false); setNotifyOffset(0); setNotifyLoading(false);
    setNotifyFilter("all"); setNotifyKind("all");
    setNotifyError(null); setNotifyItem(null); setNotifyMarking(false);
    setUploadBatches({});
    setProjectLibrary(null); setLibraryError(""); setDetail(null); setDetailLoading(false); setDetailError("");
    setSearch(""); setLibraryPage(0); setProjectFilter("all"); setAssetQuery(""); setAssetFilter("all");
  }, [token]);
  useEffect(() => {
    notifyOpen.current = token !== "" && rootPage === "notifications";
    if (notifyOpen.current) reloadNotifications();
  }, [reloadNotifications, rootPage, token]);
  useEffect(() => {
    if (!token) return;
    const timer = setInterval(() => {
      try {
        const encoded = (token.split(".")[1] ?? "").replace(/-/g, "+").replace(/_/g, "/");
        const payload = JSON.parse(atob(encoded.padEnd(encoded.length + (4 - (encoded.length % 4)) % 4, "="))) as { exp?: number };
        if (payload.exp && payload.exp * 1000 > Date.now() && payload.exp * 1000 - Date.now() < 5 * 60_000) {
          void client.refresh().then((result) => { tokenStore.set(TOKEN_KEY, result.access_token); setToken(result.access_token); }).catch((error: unknown) => { if (error instanceof ResceneApiError && error.status === 401) expire(); });
        }
      } catch { /* Non-JWT tokens cannot be proactively renewed. */ }
    }, 60_000);
    return () => clearInterval(timer);
  }, [client, expire, token, tokenStore]);
  const previousSelection = useRef(selected);
  useEffect(() => {
    if (previousSelection.current === selected) return;
    previousSelection.current = selected;
    setSelectedAssets([]); setDetail(null); setLiveJob(null); setScene(null); setArtifacts([]); setMembers([]); setSharesState({ reconstructionId: "", items: [] }); setCreatedShare(null); setTimeline([]); setInvitations([]); setAudit([]); setStaleRefresh(null); setDetailFetchedAt(null);
    setAssetQuery(""); setAssetFilter("all");
  }, [selected]);
  const listedJob = detail?.jobs.find((job) => job.id === selectedJob);
  const currentJob = listedJob;
  const liveSelected = liveJob && liveJob.id === (selectedJob || currentJob?.id) ? liveJob : undefined;
  const latest = preferredJob(liveSelected, currentJob);
  const startedAt = page === "job" && latest ? formatDateTime(latest.started_at) : "";
  const finishedAt = page === "job" && latest ? formatDateTime(latest.finished_at) : "";
  const latestRef = useRef<Job | null>(null);
  latestRef.current = latest ?? null;
  const loadedProjectId = detail?.id;
  useEffect(() => {
    if (!loadedProjectId || !selectedJob || listedJob) return;
    let active = true;
    void client.getJob(selectedJob).then((job) => {
      if (!active) return;
      if (job.project_id === loadedProjectId) setLiveJob((current) => preferredJob(current ?? undefined, job) ?? job);
      else setSelectedJob("");
    }).catch((error: unknown) => {
      if (!active) return;
      if (error instanceof ResceneApiError && error.status === 401) expire();
      else { setSelectedJob(""); setMessage(explainError(error, "无法加载选中的任务")); }
    });
    return () => { active = false; };
  }, [client, expire, listedJob?.id, loadedProjectId, selectedJob]);
  const reconstructionId = latest?.reconstruction_id ?? "";
  const activeReconstruction = useRef(reconstructionId);
  activeReconstruction.current = reconstructionId;
  useEffect(() => { setScene(null); setArtifacts([]); }, [reconstructionId]);
  const canManage = detail?.effective_role === "owner" || detail?.effective_role === "admin";
  const canWrite = canManage || detail?.effective_role === "member";
  const imageEditContext = view === "project" && rootPage === "projects" && pane === "materials" && !page;
  const imageEditContextRef = useRef(imageEditContext);
  imageEditContextRef.current = imageEditContext;
  const imageEditOpen = imageEditSession !== null
    && selected === imageEditSession.projectId
    && token !== ""
    && me?.id === imageEditSession.userId
    && writableWorkspace(detail, imageEditSession.projectId)
    && imageEditContext;
  useEffect(() => {
    if (imageEditSession && !imageEditOpen) setImageEditSession(null);
  }, [imageEditOpen, imageEditSession]);
  useEffect(() => {
    const pending = imageEditPicker.current;
    if (pending && (!imageEditContext || !token || pending.userId !== me?.id ||
      pending.projectId !== selected || !writableWorkspace(detail, pending.projectId))) imageEditPicker.current = null;
  }, [detail, imageEditContext, me?.id, selected, token]);
  const activeJobId = latest && ACTIVE[latest.status] ? latest.id : undefined;
  useEffect(() => {
    if (!token || !activeJobId) return;
    const id = activeJobId;
    // `refresh` changes identity with the token; keeping it in a ref avoids resubscribing (and replaying stages) on token renewal.
    return client.subscribeJob(id, (event: JobEvent) => {
      if ("stage" in event) {
        const row: TimelineRow = { key: `live-${++liveEventKey.current}`, jobId: id, stage: event.stage, status: event.status, progress: event.progress, message: event.message, metrics: event.metrics };
        const signature = stageSignature(row);
        setTimeline((rows) => rows.some((existing) => stageSignature(existing) === signature) ? rows : [...rows, row].slice(-100));
        setLiveJob((job) => {
          const base = job && job.id === id ? job : latestRef.current;
          if (!base || base.id !== id || base.project_id !== detailRef.current?.id) return job;
          return { ...base, progress: event.progress, current_stage: event.stage };
        });
      }
      else {
        if (event.id !== id || event.project_id !== detailRef.current?.id) return;
        setLiveJob((current) => {
          if (!current || current.id !== event.id) return event;
          const resolved = preferredJob(event, current) ?? event;
          // The tail snapshot carries authoritative progress at the same timestamp
          // as a just-returned cancel; keep the local cancel intent in that tie.
          const delayedCancel = resolved === event
            && current.cancel_requested && !event.cancel_requested
            && !TERMINAL_JOB.has(event.status) && event.status !== "QUEUED"
            && event.attempt === current.attempt
            && Date.parse(event.updated_at) === Date.parse(current.updated_at);
          return delayedCancel ? { ...event, cancel_requested: true } : resolved;
        });
        if (!ACTIVE[event.status]) void refreshRef.current();
      }
    }, (error) => {
      if (error instanceof ResceneApiError && error.status === 401) expire();
      else setMessage(`进度流中断：${explainError(error, "网络异常，请检查连接后重试。")}`);
    });
  }, [activeJobId, client, expire, token]);
  useEffect(() => {
    const id = latest?.id;
    if (!id) { setTimeline([]); return; }
    let cancelled = false;
    void client.getJobStages(id).then((rows: JobStage[]) => {
      if (cancelled) return;
      setTimeline((current) => {
        const loaded: TimelineRow[] = rows.map((row) => ({ key: row.id, jobId: id, stage: row.stage, status: row.status, progress: row.progress, message: row.message, metrics: row.metrics }));
        const signatures = new Set(loaded.map(stageSignature));
        // Events that arrived while history was loading are newer than the replay; keep them once.
        const live = current.filter((row) => row.jobId === id && row.key.startsWith("live-") && !signatures.has(stageSignature(row)));
        return [...loaded, ...live].slice(-100);
      });
    }).catch((error: unknown) => { if (!cancelled) setMessage(explainError(error, "无法加载阶段记录")); });
    return () => { cancelled = true; };
  }, [client, latest?.id]);
  useEffect(() => {
    const id = latest?.id;
    const level = logLevel || undefined;
    const generation = ++logsGeneration.current;
    earlierJob.current = "";
    setLoadingEarlierJob("");
    setLogs([]);
    setLogEarlierDone(false);
    setLogError(null);
    if (!id || page !== "job-logs" || rootPage !== "projects" || !token) return;
    const credential = client.getToken();
    const current = () => generation === logsGeneration.current && credential === client.getToken();
    let pending = false;
    let firstPage = true;
    let lastId: number | undefined;
    let completed = false;
    const read = async () => {
      if (pending || !current()) return;
      pending = true;
      if (firstPage) setLogsLoading(true);
      try {
        const batch = await client.listJobLogs(id, { afterId: lastId, limit: 200, level });
        if (!current()) return;
        setLogError((error) => error?.earlier ? error : null);
        if (batch.length) {
          lastId = batch[batch.length - 1].id;
          setLogs((rows) => {
            const seen = new Set(rows.map((line) => line.id));
            return [...rows, ...batch.filter((line) => {
              if (seen.has(line.id)) return false;
              seen.add(line.id);
              return true;
            })];
          });
        }
        completed = !ACTIVE[latestRef.current?.status ?? ""] && batch.length < 200;
        firstPage = false;
      } catch (error) {
        if (!current()) return;
        if (error instanceof ResceneApiError && error.status === 401) expire();
        else setLogError({ message: explainError(error, "无法加载运行日志"), earlier: false });
      } finally {
        pending = false;
        if (current()) setLogsLoading(false);
      }
    };
    pollLogs.current = () => { void read(); };
    void read();
    const timer = setInterval(() => {
      if (document.hidden) return;
      if (!completed || ACTIVE[latestRef.current?.status ?? ""]) void read();
    }, 3000);
    const onVisibility = () => {
      if (document.hidden) return;
      pollLogs.current?.();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      logsGeneration.current += 1;
      pollLogs.current = null;
      clearInterval(timer);
    };
  }, [client, expire, latest?.id, logLevel, page, rootPage, token]);
  useEffect(() => {
    if (!selected || !detail || page !== "project-management") return;
    let cancelled = false;
    const fail = (error: unknown, fallback: string) => { if (!cancelled) setMessage(explainError(error, fallback)); };
    void client.listMembers(selected).then((list) => { if (!cancelled) setMembers(list); }).catch((error: unknown) => fail(error, "无法加载成员"));
    if (detail.effective_role === "owner" || detail.effective_role === "admin") {
      void client.listInvitations(selected).then((list) => { if (!cancelled) setInvitations(list); }).catch((error: unknown) => fail(error, "无法加载邀请"));
    } else {
      setInvitations([]);
    }
    return () => { cancelled = true; };
  }, [client, detail?.effective_role, page, selected]);
  const loadShares = useCallback(async (id: string) => {
    const request = ++shareRequest.current;
    const list = await client.listShares(id);
    if (request !== shareRequest.current || activeReconstruction.current !== id) return;
    setSharesState({ reconstructionId: id, items: list });
  }, [client]);
  useEffect(() => {
    setSharesState({ reconstructionId: "", items: [] }); setCreatedShare(null);
    if (!reconstructionId || !["result", "downloads", "shares"].includes(page)) return;
    const id = reconstructionId;
    let cancelled = false;
    const fail = (error: unknown, fallback: string) => {
      if (cancelled || activeReconstruction.current !== id) return;
      if (error instanceof ResceneApiError && error.status === 401) expire();
      else setMessage(explainError(error, fallback));
    };
    void client.getManifest(id).then((manifest) => { if (!cancelled && activeReconstruction.current === id) setArtifacts(manifest.artifacts); }).catch((error: unknown) => fail(error, "无法加载产物"));
    if (canWrite && page === "shares") void loadShares(id).catch((error: unknown) => fail(error, "无法加载分享"));
    return () => { cancelled = true; };
  }, [canWrite, client, expire, loadShares, page, reconstructionId]);
  function runAction(action: () => Promise<void>) { void action().catch((error: unknown) => { if (error instanceof ResceneApiError && error.status === 401) expire(); else setMessage(explainError(error, "操作失败")); }); }
  const shares = sharesState.reconstructionId === reconstructionId ? sharesState.items : [];
  const activeCreatedShare = createdShare?.reconstructionId === reconstructionId ? createdShare : null;
  function runShareAction(id: string, action: () => Promise<void>) {
    void action().catch((error: unknown) => {
      if (error instanceof ResceneApiError && error.status === 401) { expire(); return; }
      if (activeReconstruction.current !== id) return;
      setMessage(explainError(error, "操作失败"));
    });
  }
  async function issueInvitation(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (issuingInvitation) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const context = invitationContext.current;
    setIssuedInvitation(null);
    setIssuingInvitation(true);
    setMessage("");
    try {
      const result = await client.addMember(selected, String(data.get("email")), data.get("role") as MemberRole);
      if (context !== invitationContext.current) return;
      form.reset();
      if (result.status === "invited") {
        if (result.claim_code) setIssuedInvitation({ projectId: selected, email: result.email, code: result.claim_code });
        else setMessage("当前服务端版本无法提供领取码。请在升级后重新签发邀请。");
        const pending = await client.listInvitations(selected);
        if (context === invitationContext.current) setInvitations(pending);
      } else {
        setMessage("该账号已是项目成员，可在成员列表调整角色。");
      }
    } catch (error) {
      if (context === invitationContext.current) {
        if (error instanceof ResceneApiError && error.status === 401) expire();
        else setMessage(explainError(error, "签发邀请失败"));
      }
    } finally {
      setIssuingInvitation(false);
    }
  }
  async function acceptInvitation(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const code = String(new FormData(form).get("code") ?? "").trim();
    if (!code || acceptingInvitation) return;
    const context = invitationContext.current;
    setAcceptingInvitation(true);
    setMessage("");
    try {
      const result = await client.acceptInvitation(code);
      form.reset();
      if (context !== invitationContext.current) return;
      setSearch("");
      selectProject(result.project_id);
      setMessage("已领取邀请。");
      if (result.project_id === selected) await refresh();
    } catch (error) {
      if (context === invitationContext.current) {
        if (error instanceof ResceneApiError && error.status === 401) expire();
        else setMessage(explainError(error, "领取邀请失败"));
      }
    } finally {
      setAcceptingInvitation(false);
    }
  }
  function selectProject(id: string) {
    setView("project");
    if (id === selected && id) return;
    pendingPage.current = null; setPageRequest(null); setFailedPage(null);
    setPage(""); setRootPage("projects");
    imageEditPicker.current = null;
    setImageEditSession(null);
    setSelected(id);
    setSelectedJob("");
    setAssetPages([""]);
    setJobPages([""]);
    setPane("materials");
    setMaterialError("");
    setDetail(null);
    setDetailLoading(Boolean(id));
    setDetailError("");
    setStaleRefresh(null);
    setDetailFetchedAt(null);
    tokenStore.remove(JOB_KEY);
    if (id) tokenStore.set(PROJECT_KEY, id);
    else tokenStore.remove(PROJECT_KEY);
  }
  function goRoot(next: QuickActionDestination) {
    if (next === "settings") setSettingsVisit((value) => value + 1);
    if (next === "new-project" || next === "claim-invite") {
      setRootPage("projects");
      setPage(next);
    } else {
      setRootPage(next);
      setPage("");
    }
    setView("project");
    setNotifyItem(null);
  }
  function dismissQuickActions() {
    const trigger = quickRequest?.trigger;
    setQuickRequest(null);
    if (trigger?.isConnected && !trigger.closest("[inert], [hidden]")) trigger.focus();
    else asideRef.current?.querySelector<HTMLElement>('nav[aria-label="主导航"] button[aria-current="page"]')?.focus();
  }
  function selectQuickAction(choice: QuickActionChoice) {
    if (!quickOpen || client.getToken() !== token ||
      ("projectId" in choice && !projects.some(project => project.id === choice.projectId))) {
      dismissQuickActions();
      return;
    }
    setQuickRequest(null);
    quickPageFocus.current = true;
    if ("projectId" in choice) {
      goRoot("projects");
      selectProject(choice.projectId);
    } else {
      if (choice.destination === "projects") selectProject("");
      goRoot(choice.destination);
    }
  }
  function filterNotifications(filter: NotifyFilter, kind: NotifyKindFilter) {
    if (filter === notifyFilterRef.current && kind === notifyKindRef.current) return;
    notifyFilterRef.current = filter;
    notifyKindRef.current = kind;
    setNotifyFilter(filter);
    setNotifyKind(kind);
    setNotifications([]);
    setNotifyOffset(0);
    setNotifyHasMore(false);
    void loadNotifications(filter);
  }
  async function markNotifications(ids?: string[]) {
    if (notifyMarking) return;
    const mark = ++notifyMarkRequest.current;
    const credential = client.getToken();
    setNotifyMarking(true);
    try {
      await client.markNotificationsRead(ids);
      if (mark !== notifyMarkRequest.current || credential !== client.getToken()) return;
      setNotifyItem((item) => item && (!ids || ids.includes(item.id)) ? { ...item, read_at: new Date().toISOString() } : item);
      await Promise.all([loadNotifications(), loadUnread()]);
    } catch (error) {
      if (mark !== notifyMarkRequest.current || credential !== client.getToken()) return;
      if (error instanceof ResceneApiError && error.status === 401) expire();
      else setMessage(explainError(error, "标记已读失败"));
    } finally {
      if (mark === notifyMarkRequest.current) setNotifyMarking(false);
    }
  }
  function openNotifiedProject(item: AppNotification) {
    if (!item.project_id) return;
    setNotifyItem(null);
    setRootPage("projects");
    selectProject(item.project_id);
    if (item.job_id) { selectJob(item.job_id); setPane("tasks"); setPage("job"); }
  }
  const previousPage = useRef("");
  useEffect(() => {
    if (page && !previousPage.current) {
      const workspace = document.querySelector<HTMLElement>(".workspace");
      if (typeof workspace?.scrollIntoView === "function") workspace.scrollIntoView({ block: "start" });
    }
    previousPage.current = page;
  }, [page]);
  useEffect(() => {
    const heading = document.querySelector<HTMLElement>(".workspace h1")
      ?? document.querySelector<HTMLElement>('.settings-nav button[aria-current="page"]');
    if (!heading) return;
    heading.focus();
  }, [detail?.id, notifyItem?.id, page, rootPage, view]);
  useEffect(() => {
    if (!quickPageFocus.current || quickRequest) return;
    const heading = document.querySelector<HTMLElement>(".workspace h1, .workspace .empty h2[tabindex='-1']");
    if (!heading) return;
    quickPageFocus.current = false;
    heading.focus();
  }, [quickRequest, detail?.id, detailError, libraryError, visibleLibrary, page, rootPage]);
  const previousView = useRef(view);
  useEffect(() => {
    const returning = previousView.current === "admin" && view === "project";
    previousView.current = view;
    if (!returning) return;
    const frame = requestAnimationFrame(() => {
      document.querySelector<HTMLButtonElement>('.settings-nav [data-category="admin"]')?.focus();
    });
    return () => cancelAnimationFrame(frame);
  }, [view]);
  function backFromPage() {
    if (page === "job-logs") setPage("job");
    else if (page === "downloads" || page === "shares") setPage("result");
    else if (page === "result") setPage(resultOrigin === "results" ? "" : "job");
    else setPage("");
  }
  const pageBackLabel = page === "job" ? "← 返回任务" : page === "job-logs" || (page === "result" && resultOrigin === "job") ? "← 返回任务详情" : page === "result" ? "← 返回结果" : page === "downloads" || page === "shares" ? "← 返回成果" : "← 返回设置";
  function selectJob(id: string) {
    if (id !== selectedJob) { setTimeline([]); setArtifacts([]); setScene(null); }
    setSelectedJob(id); tokenStore.set(JOB_KEY, id); setLiveJob(null);
  }
  function requestPage(candidate: { kind: "assets" | "jobs"; stack: string[]; projectId: string }) {
    if (pendingPage.current || candidate.projectId !== selectedRef.current) return;
    pendingPage.current = candidate; setPageRequest(candidate); setFailedPage(null); setDetailLoading(true);
    void refreshRef.current();
  }
  function changePage(which: "assets" | "jobs", cursor?: string) {
    const current = which === "assets" ? assetPages : jobPages;
    if (detailLoading || pendingPage.current || (cursor && current.includes(cursor)) || (!cursor && current.length === 1)) return;
    requestPage({ kind: which, stack: cursor ? [...current, cursor] : current.slice(0, -1), projectId: selected });
  }
  function chooseAssets(assets: Asset[], imagesOnly = false) {
    try {
      const next = selectWorkspaceAssets(selectedAssets, assets, imagesOnly);
      setSelectedAssets(next);
      persistSelection(selected, next);
      setMaterialError("");
    } catch (error) { setMaterialError(explainError(error, "无法选择素材")); }
  }
  function updateProjectPreferences(next: typeof projectPrefs) {
    setProjectPrefs(next);
    saveCollectionPrefs(PROJECT_PREFS_KEY, next);
    setLibraryPage(0);
  }
  function updateAssetPreferences(next: typeof assetPrefs) {
    setAssetPrefs(next);
    saveCollectionPrefs(ASSET_PREFS_KEY, next);
  }
  function sortProjectsBy(key: ProjectSortKey) {
    updateProjectPreferences({
      ...projectPrefs,
      sort: key,
      direction: projectPrefs.sort === key ? (projectPrefs.direction === "asc" ? "desc" : "asc") : defaultDirection(PROJECT_SORTS, key),
    });
  }
  function sortAssetsBy(key: AssetSortKey) {
    updateAssetPreferences({
      ...assetPrefs,
      sort: key,
      direction: assetPrefs.sort === key ? (assetPrefs.direction === "asc" ? "desc" : "asc") : defaultDirection(ASSET_SORTS, key),
    });
  }
  function clearProjectFilters() {
    setSearch("");
    setProjectFilter("all");
    setLibraryPage(0);
  }
  function clearAssetFilters() {
    setAssetQuery("");
    setAssetFilter("all");
  }
  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (authBusyRef.current) return;
    authBusyRef.current = true;
    const form = new FormData(event.currentTarget);
    setAuthPending(true);
    try {
      const result = await client.login(String(form.get("identifier") ?? "").trim(), String(form.get("password") ?? ""));
      tokenStore.set(TOKEN_KEY, result.access_token);
      setToken(result.access_token);
      setPage(""); setAuthIdentifier(""); setAuthPassword(""); setCodeFeedback(null); setMessage("");
    } catch (error) {
      if (error instanceof ResceneApiError && (error.status === 401 || error.status === 403)) setMessage("邮箱、用户名或密码不正确。");
      else setMessage(explainError(error, "登录失败"));
    } finally { authBusyRef.current = false; setAuthPending(false); }
  }
  async function register(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (authBusyRef.current) return;
    authBusyRef.current = true;
    const form = new FormData(event.currentTarget);
    setAuthPending(true);
    const email = String(form.get("email") ?? "").trim();
    const password = String(form.get("password") ?? "");
    const confirm = String(form.get("confirm") ?? "");
    try {
      if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) throw new Error("请输入有效的邮箱地址。");
      if (password.length < 12) throw new Error("密码至少 12 位。");
      if (password !== confirm) throw new Error("两次输入的密码不一致。");
      const result = await client.register(email, password);
      tokenStore.set(TOKEN_KEY, result.access_token);
      setToken(result.access_token);
      setPage(""); setAuthPassword(""); setAuthConfirm("");
      setMessage("");
      setAuthMode("login");
    } catch (error) {
      if (error instanceof ResceneApiError && error.status === 409) setMessage("该邮箱已注册，请直接登录。");
      else setMessage(explainError(error, "注册失败"));
    } finally { authBusyRef.current = false; setAuthPending(false); }
  }
  useEffect(() => {
    if (codeCooldown <= 0) return;
    const timer = window.setTimeout(() => setCodeCooldown((value) => Math.max(0, value - 1)), 1000);
    return () => window.clearTimeout(timer);
  }, [codeCooldown]);
  useEffect(() => {
    if (!focusAuthHeadingRef.current) return;
    focusAuthHeadingRef.current = false;
    authHeadingRef.current?.focus();
  }, [authMode]);
  function changeAuthEmail(value: string) {
    setAuthEmail(value);
    authEmailRef.current = value;
    authEmailRevisionRef.current += 1;
    setCodeFeedback((feedback) => (feedback && feedback.email !== value.trim() ? null : feedback));
  }
  function switchAuthMode(next: AuthMode) {
    if (authBusyRef.current || codeBusyRef.current) return;
    focusAuthHeadingRef.current = true;
    setAuthMode(next);
    setAuthPassword("");
    setAuthConfirm("");
    setAuthCode("");
    setCodeFeedback(null);
    setShowPassword(false);
    setMessage("");
  }
  async function sendAuthCode() {
    if (authBusyRef.current || codeBusyRef.current || codeCooldown > 0) return;
    const email = authEmail.trim();
    if (!EMAIL_PATTERN.test(email)) { setMessage("请输入有效的邮箱地址。"); return; }
    const purpose = authMode === "reset" ? "reset" : "login";
    const emailRevision = authEmailRevisionRef.current;
    const stillCurrent = () => authEmailRevisionRef.current === emailRevision && authEmailRef.current.trim() === email;
    codeBusyRef.current = true;
    setCodePending(true);
    setMessage("");
    setCodeFeedback(null);
    try {
      await client.requestEmailCode(email, purpose);
      setCodeCooldown(60);
      if (stillCurrent()) setCodeFeedback({ tone: "accepted", purpose, email });
    } catch (error) {
      if (stillCurrent()) setCodeFeedback({ tone: "failed", purpose, email, message: explainError(error, "验证码发送失败，请稍后重试。") });
    } finally { codeBusyRef.current = false; setCodePending(false); }
  }
  async function loginWithCode(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (authBusyRef.current || codeBusyRef.current) return;
    const email = authEmail.trim();
    const code = authCode.trim();
    if (!EMAIL_PATTERN.test(email)) { setMessage("请输入有效的邮箱地址。"); return; }
    if (!/^\d{6}$/.test(code)) { setMessage("请输入 6 位验证码。"); return; }
    authBusyRef.current = true;
    setAuthPending(true);
    setMessage("");
    try {
      const result = await client.loginWithEmailCode(email, code);
      tokenStore.set(TOKEN_KEY, result.access_token);
      setToken(result.access_token);
      setPage("");
      setAuthCode("");
      setCodeFeedback(null);
    } catch (error) {
      if (error instanceof ResceneApiError && error.status === 401) setMessage("验证码无效或已过期，请重新获取。");
      else if (error instanceof ResceneApiError && error.status === 429) setMessage("操作过于频繁，请稍后再试。");
      else setMessage(explainError(error, "登录失败"));
    } finally { authBusyRef.current = false; setAuthPending(false); }
  }
  async function resetPassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (authBusyRef.current || codeBusyRef.current) return;
    const email = authEmail.trim();
    const code = authCode.trim();
    if (!EMAIL_PATTERN.test(email)) { setMessage("请输入有效的邮箱地址。"); return; }
    if (!/^\d{6}$/.test(code)) { setMessage("请输入 6 位验证码。"); return; }
    if (authPassword.length < 12) { setMessage("密码至少 12 位。"); return; }
    if (authPassword !== authConfirm) { setMessage("两次输入的密码不一致。"); return; }
    authBusyRef.current = true;
    setAuthPending(true);
    setMessage("");
    try {
      const result = await client.resetPasswordWithEmailCode(email, code, authPassword);
      tokenStore.set(TOKEN_KEY, result.access_token);
      setToken(result.access_token);
      setPage("");
      setAuthCode("");
      setAuthPassword("");
      setAuthConfirm("");
      setCodeFeedback(null);
      setAuthMode("login");
    } catch (error) {
      if (error instanceof ResceneApiError && error.status === 401) setMessage("验证码无效或已过期，请重新获取。");
      else if (error instanceof ResceneApiError && error.status === 429) setMessage("操作过于频繁，请稍后再试。");
      else setMessage(explainError(error, "重置密码失败"));
    } finally { authBusyRef.current = false; setAuthPending(false); }
  }
  async function signOut() { let failed = false; try { await client.logout(); } catch { failed = true; } finally { clearStoredSelections(); client.setToken(null); tokenStore.remove(TOKEN_KEY); tokenStore.remove(PROJECT_KEY); tokenStore.remove(JOB_KEY); setToken(""); setMe(null); setSessionAppearance(null); setSelected(""); setPage(""); setRootPage("projects"); setSettingsCategory("account"); setAuthIdentifier(""); setAuthEmail(""); authEmailRef.current = ""; setAuthPassword(""); setAuthConfirm(""); setCodeFeedback(null); setMessage(failed ? "已在本设备退出，但无法确认其他设备的会话已撤销；请重新登录后重试。" : ""); } }
  function changePassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const next = String(data.get("new") ?? "");
    if (next !== String(data.get("confirm") ?? "")) { setMessage("两次输入的新密码不一致。"); return; }
    runAction(async () => {
      const result = await client.changePassword(String(data.get("current") ?? ""), next);
      tokenStore.set(TOKEN_KEY, result.access_token);
      setToken(result.access_token);
      form.reset();
      setMessage("密码已更新，其他设备已退出登录。");
    });
  }
  async function createProject(form: HTMLFormElement) {
    const name = String(new FormData(form).get("name") ?? "").trim();
    if (!name) throw new Error("请输入项目名称");
    const attempt = projectAttempt.current?.name === name ? projectAttempt.current : { name, key: newIdempotencyKey() };
    projectAttempt.current = attempt;
    const project = await client.createProject(name, attempt.key);
    projectAttempt.current = null;
    form.reset();
    selectProject(project.id);
    await refresh();
  }
  function settleUploads(projectId: string) {
    setUploadBatches((batches) => {
      const batch = batches[projectId];
      if (!batch) return batches;
      const items = batch.items.filter((item) => item.status !== "完成" && item.status !== "已取消");
      if (items.length) return { ...batches, [projectId]: { ...batch, items, busy: false } };
      const next = { ...batches };
      delete next[projectId];
      return next;
    });
  }
  async function removeAsset(assetRow: Asset) {
    const approved = await confirm({
      title: "删除素材",
      message: `确定删除「${assetRow.filename}」？`,
      confirmLabel: "删除",
      destructive: true,
    });
    if (!approved) return;
    setMaterialError("");
    runAction(async () => {
      try {
        await client.deleteAsset(assetRow.id);
      } catch (error) {
        if (error instanceof ResceneApiError && error.status === 401) { expire(); return; }
        setMaterialError(explainError(error, "删除失败"));
        return;
      }
      const next = selectedAssetsRef.current.filter((item) => item.id !== assetRow.id);
      setSelectedAssets(next);
      persistSelection(selected, next);
      await refresh();
      setMessage("素材已删除");
    });
  }
  function patchUpload(projectId: string, index: number, patch: Partial<UploadItem>) {
    setUploadBatches((batches) => {
      const batch = batches[projectId];
      if (!batch?.items[index]) return batches;
      return { ...batches, [projectId]: { ...batch, items: batch.items.map((item, n) => n === index ? { ...item, ...patch } : item) } };
    });
  }
  async function transfer(file: File, projectId: string, index: number, controller: AbortController) {
    patchUpload(projectId, index, { status: "上传中", retryable: false });
    try {
      await uploader.upload({ projectId, file, signal: controller.signal }, (progress) => patchUpload(projectId, index, { progress, status: "上传中" }));
      patchUpload(projectId, index, { progress: 100, status: "完成" });
    } catch (error) {
      if (controller.signal.aborted) {
        patchUpload(projectId, index, { status: "已取消", retryable: false });
        setMessage(`已取消上传 ${file.name}`);
      } else {
        patchUpload(projectId, index, { status: `失败：${explainError(error, "上传失败")}`, retryable: true });
      }
    } finally {
      if (uploadAbort.current === controller) uploadAbort.current = null;
    }
  }
  function cancelUpload(projectId: string) {
    const controller = uploadAbort.current;
    if (!controller || controller.signal.aborted) return;
    controller.abort();
    setMessage("正在取消上传…");
    setUploadBatches((batches) => batches[projectId] ? { ...batches, [projectId]: { ...batches[projectId], items: batches[projectId]!.items.map((item) => item.status === "上传中" ? { ...item, status: "正在取消…" } : item) } } : batches);
  }
  async function runUploads(list: File[], projectId: string) {
    try {
      for (let index = 0; index < list.length; index++) {
        const controller = new AbortController();
        uploadAbort.current = controller;
        await transfer(list[index], projectId, index, controller);
      }
      if (selectedRef.current === projectId) await refresh();
    } catch (error) {
      if (selectedRef.current === projectId) setMaterialError(explainError(error, "无法刷新素材"));
    } finally {
      settleUploads(projectId);
    }
  }
  async function upload(projectId: string, list: File[], isEditCurrent?: () => boolean): Promise<"queued" | "cancelled" | "failed"> {
    const editing = isEditCurrent !== undefined;
    const current = isEditCurrent ?? (() => true);
    if (!list.length || !projectId || uploadBatchesRef.current[projectId]?.busy ||
      !writableWorkspace(detailRef.current, projectId) || !current() ||
      (editing && selectedRef.current !== projectId)) return "failed";
    let queued = false;
    setUploadBatches((batches) => ({ ...batches, [projectId]: { busy: true, items: [] } }));
    setMaterialError("");
    try {
      setMessage("正在检查素材…");
      const warnings = await inspectMedia(list, async (file) => new Uint8Array(await file.slice(0, 16).arrayBuffer()), async (file) => {
        const bitmap = await createImageBitmap(file, { resizeWidth: SAMPLE_SIDE, resizeHeight: SAMPLE_SIDE })
          .catch(() => { throw new Error("无法解码图片"); });
        try {
          const canvas = document.createElement("canvas");
          canvas.width = canvas.height = SAMPLE_SIDE;
          const context = canvas.getContext("2d");
          if (!context) return null;
          context.drawImage(bitmap, 0, 0, SAMPLE_SIDE, SAMPLE_SIDE);
          return context.getImageData(0, 0, SAMPLE_SIDE, SAMPLE_SIDE).data;
        } finally { bitmap.close(); }
      });
      if (!current()) return "cancelled";
      setMessage("");
      if (warnings.length) {
        const approved = await confirm({
          title: "素材检查提示",
          message: summarizeMediaWarnings(warnings),
          confirmLabel: "仍然上传",
          cancelLabel: "重新选择",
        });
        if (!approved) return "cancelled";
        if (!current()) return "cancelled";
      }
      if (!writableWorkspace(detailRef.current, projectId) || (editing && selectedRef.current !== projectId)) return "cancelled";
      setUploadBatches((batches) => ({ ...batches, [projectId]: { busy: true, items: list.map((file) => ({ name: file.name, progress: 0, status: "等待上传", file, projectId })) } }));
      queued = true;
      void runUploads(list, projectId);
      return "queued";
    } catch (error) {
      if (selectedRef.current === projectId && current()) {
        setMessage("");
        setMaterialError(error instanceof MediaPreflightError ? error.message : explainError(error, "素材检查失败"));
        return "failed";
      }
      return "cancelled";
    } finally {
      if (!queued) {
        settleUploads(projectId);
        setMessage((current) => current === "正在检查素材…" ? "" : current);
      }
    }
  }
  function startImageEditPicker(): void {
    const input = imageEditInputRef.current;
    const projectId = selectedRef.current;
    const userId = meRef.current?.id;
    if (!input || !projectId || !userId || imageEditSessionRef.current || uploadBatchesRef.current[projectId]?.busy ||
      !imageEditContextRef.current || !writableWorkspace(detailRef.current, projectId) || client.getToken() !== token) return;
    imageEditPicker.current = { id: ++imageEditSequence.current, projectId, userId };
    input.click();
  }
  function chooseImageEdit(files: File[]): void {
    const scope = imageEditPicker.current;
    imageEditPicker.current = null;
    if (!scope || !files.length || selectedRef.current !== scope.projectId || meRef.current?.id !== scope.userId ||
      !imageEditContextRef.current || !writableWorkspace(detailRef.current, scope.projectId) ||
      imageEditSessionRef.current || uploadBatchesRef.current[scope.projectId]?.busy || client.getToken() !== token) return;
    setMaterialError("");
    setMessage("");
    setImageEditSession({ ...scope, files });
  }
  function closeImageEdit(focus = true): void {
    setImageEditSession(null);
    if (focus) requestAnimationFrame(() => {
      if (imageEditTriggerRef.current?.isConnected) imageEditTriggerRef.current.focus();
    });
  }
  async function handoffImageEdit(files: File[], isCurrent: () => boolean): Promise<"queued" | "cancelled" | "failed"> {
    const session = imageEditSessionRef.current;
    const current = (): boolean => Boolean(session &&
      imageEditSessionRef.current === session &&
      selectedRef.current === session.projectId &&
      client.getToken() !== "" &&
      meRef.current?.id === session.userId &&
      writableWorkspace(detailRef.current, session.projectId) &&
      imageEditContextRef.current &&
      isCurrent());
    if (!session || !current()) return "cancelled";
    const outcome = await upload(session.projectId, files, current);
    if (outcome !== "failed" && imageEditSessionRef.current === session) closeImageEdit();
    return outcome;
  }
  async function retryUpload(index: number) {
    const projectId = selected;
    const batch = uploadBatches[projectId];
    const item = batch?.items[index];
    if (!item?.file || !item.projectId || batch?.busy) return;
    setUploadBatches((batches) => batches[projectId] ? { ...batches, [projectId]: { ...batches[projectId], busy: true } } : batches);
    const controller = new AbortController();
    uploadAbort.current = controller;
    try {
      await transfer(item.file, item.projectId, index, controller);
      if (selectedRef.current === projectId) await refresh();
    } finally {
      settleUploads(projectId);
    }
  }
  async function createJob() {
    if (createLock.current || !selected || !canWrite) return;
    if (!selectedAssets.length) throw new Error("请先选择至少一个素材");
    const ids = selectedAssets.map((asset) => asset.id);
    const signature = JSON.stringify([selected, profile, [...ids].sort()]);
    const attempt = jobAttempt.current?.signature === signature ? jobAttempt.current : { signature, key: newIdempotencyKey() };
    jobAttempt.current = attempt;
    createLock.current = true; setCreating(true);
    try {
      const job = await client.createJob(selected, profile, ids, attempt.key);
      jobAttempt.current = null;
      if (selectedRef.current !== job.project_id) return;
      selectJob(job.id); setLiveJob(job); setPane("tasks"); setPage("job"); setMessage("任务已进入队列"); await refresh();
    } finally { createLock.current = false; setCreating(false); }
  }
  async function openScene(id: string, kind?: string) {
    const manifest = await client.getManifest(id);
    if (activeReconstruction.current !== id) return;
    const artifactRow = kind
      ? manifest.artifacts.find((item) => item.kind === kind)
      : manifest.artifacts.find((item) => item.kind === "spz") ?? manifest.artifacts.find((item) => item.kind === "ply");
    if (!artifactRow) throw new Error(kind ? `该重建没有 ${kind.toUpperCase()} 产物` : "该重建没有可查看的 SPZ 或 PLY 产物");
    const trigger = document.activeElement;
    if (trigger instanceof HTMLElement && trigger !== document.body) {
      const rect = trigger.getBoundingClientRect();
      sceneOrigin.current = { left: rect.left, top: rect.top, width: rect.width, height: rect.height };
    } else {
      sceneOrigin.current = null;
    }
    sceneClosing.current = false;
    setArtifacts(manifest.artifacts);
    setViewerStatus("");
    setScene({ reconstructionId: id, kind: artifactRow.kind });
  }

  /** `animated: false` when a drag already carried the sheet off-screen. */
  function closeScene(animated = true) {
    const dialog = sceneDialog.current;
    if (!dialog || sceneClosing.current) return;
    sceneClosing.current = true;
    let done = false;
    let timer = 0;
    const finish = () => {
      if (done) return;
      done = true;
      window.clearTimeout(timer);
      if (dialog.open && typeof dialog.close === "function") dialog.close();
      else dialog.removeAttribute("open");
      dialog.style.transform = "";
      setScene(null);
      sceneClosing.current = false;
    };
    if (!animated || !motionEnabled()) { finish(); return; }
    if (sceneNarrow) {
      void animate(dialog, { y: ["0%", "100%"], opacity: [1, 0.35] }, { type: "spring", ...toMotionSpring(SPRING.sheet) }).then(finish);
      timer = window.setTimeout(finish, 700);
      return;
    }
    const panel = dialog.querySelector<HTMLElement>(".scene-panel");
    if (!panel) { finish(); return; }
    const rect = panel.getBoundingClientRect();
    const origin = sceneOrigin.current;
    const to: Keyframe = rect.width && rect.height && origin
      ? {
          transform: `translate(${origin.left + origin.width / 2 - (rect.left + rect.width / 2)}px, ${origin.top + origin.height / 2 - (rect.top + rect.height / 2)}px) scale(${Math.max(0.2, Math.min(1, origin.width / rect.width))})`,
          opacity: 0,
        }
      : { transform: "scale(0.96)", opacity: 0 };
    const animation = panel.animate(
      [{ transform: "translate(0, 0) scale(1)", opacity: 1 }, to],
      { duration: 320, easing: "cubic-bezier(0.32, 0.72, 0, 1)", fill: "forwards" },
    );
    animation.addEventListener("finish", finish);
    animation.addEventListener("cancel", finish);
    // A stalled compositor must never trap the user behind a modal.
    timer = window.setTimeout(finish, 500);
  }

  useEffect(() => {
    const dialog = sceneDialog.current;
    if (!scene || !dialog || dialog.open) return;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    sceneClosing.current = false;
    if (!motionEnabled()) return;
    if (sceneNarrow) {
      animate(dialog, { y: ["100%", "0%"], opacity: [0.7, 1] }, { type: "spring", ...toMotionSpring(SPRING.sheet) });
      return;
    }
    const panel = dialog.querySelector<HTMLElement>(".scene-panel");
    const origin = sceneOrigin.current;
    if (!panel || !origin) return;
    const rect = panel.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const scale = Math.max(0.2, Math.min(1, origin.width / rect.width));
    const originX = origin.left + origin.width / 2 - (rect.left + rect.width / 2);
    const originY = origin.top + origin.height / 2 - (rect.top + rect.height / 2);
    panel.animate(
      [{ transform: `translate(${originX}px, ${originY}px) scale(${scale})`, opacity: 0 }, { transform: "translate(0, 0) scale(1)", opacity: 1 }],
      { duration: 320, easing: "cubic-bezier(0.32, 0.72, 0, 1)" },
    );
  }, [scene, sceneNarrow]);

  const sceneDrag = useDragDismiss({
    axis: "y",
    dimension: typeof window === "undefined" ? 800 : window.innerHeight,
    disabled: !sceneNarrow,
    onProgress: (offset) => {
      const dialog = sceneDialog.current;
      if (dialog) dialog.style.transform = offset === 0 ? "" : `translateY(${offset}px)`;
    },
    onDismiss: () => closeScene(false),
  });
  async function copy(text: string) { try { await navigator.clipboard.writeText(text); } catch { const area = document.createElement("textarea"); area.value = text; document.body.append(area); area.select(); document.execCommand("copy"); area.remove(); } setMessage("链接已复制"); }
  async function shareLink(text: string) {
    if (typeof navigator.share === "function") {
      try { await navigator.share({ title: "ReScene 场景", text: "查看 ReScene 三维场景", url: text }); return; }
      catch (error) { if (error instanceof DOMException && error.name === "AbortError") return; }
    }
    await copy(text);
  }
  async function refreshArtifacts(id: string) { const manifest = await client.getManifest(id); if (activeReconstruction.current === id) setArtifacts(manifest.artifacts); }
  async function loadEarlierLogs() {
    const jobId = latest?.id;
    const first = logs[0];
    if (!jobId || !first || earlierJob.current === jobId) return;
    const generation = logsGeneration.current;
    const credential = client.getToken();
    const current = () => jobId === latestRef.current?.id && generation === logsGeneration.current && credential === client.getToken();
    earlierJob.current = jobId;
    setLoadingEarlierJob(jobId);
    setLogError(null);
    try {
      const older = await client.listJobLogs(jobId, { beforeId: first.id, limit: 200, level: logLevel || undefined });
      if (!current()) return;
      setLogEarlierDone(older.length < 200);
      if (older.length === 0) return;
      setLogs((current) => {
        const seen = new Set(current.map((line) => line.id));
        return [...older.filter((line) => !seen.has(line.id)), ...current];
      });
    } catch (error) {
      if (!current()) return;
      if (error instanceof ResceneApiError && error.status === 401) expire();
      else setLogError({ message: explainError(error, "无法加载更早的日志"), earlier: true });
    } finally {
      if (current()) {
        earlierJob.current = "";
        setLoadingEarlierJob("");
      }
    }
  }
  async function removeMember(member: ProjectMember) {
    const approved = await confirm({
      title: "移除成员",
      message: `确定移除 ${member.email}？`,
      confirmLabel: "移除",
      destructive: true,
    });
    if (!approved) return;
    runAction(async () => {
      await client.removeMember(selected, member.user_id);
      setMembers(await client.listMembers(selected));
    });
  }
  async function deleteProject() {
    const approved = await confirm({
      title: "删除项目",
      message: `确定删除项目“${detail?.name}”？此操作不可撤销。`,
      confirmLabel: "删除",
      destructive: true,
    });
    if (!approved) return;
    runAction(async () => {
      const credential = client.getToken();
      await client.deleteProject(selected);
      if (client.getToken() !== credential) return;
      setProjectLibrary(current => current && current.owner === me?.id
        ? { ...current, items: current.items.filter(project => project.id !== selected) } : current);
      selectProject("");
      setMessage("项目已删除");
    });
  }
  async function revokeShare(share: ShareSummary) {
    const approved = await confirm({
      title: "撤销分享",
      message: "撤销后该链接将无法访问。",
      confirmLabel: "撤销",
      destructive: true,
    });
    if (!approved) return;
    runShareAction(reconstructionId, async () => {
      const id = reconstructionId;
      await client.revokeShare(share.id);
      if (activeReconstruction.current !== id) return;
      setCreatedShare(null);
      await loadShares(id);
    });
  }
  const artifact = scene && artifacts.find((item) => item.kind === scene.kind);
  const uploadBatch = uploadBatches[selected];
  const uploads = uploadBatch?.items ?? [];
  const uploading = uploadBatch?.busy ?? false;
  const derivedUnread = notifications.filter((item) => item.read_at === null).length;
  const unread = unreadCount ?? derivedUnread;
  const tabbarVisible = narrow && !keyboardOpen && view !== "admin"
    && (rootPage === "notifications" ? !notifyItem : rootPage === "settings" ? true : !selected && !page);
  const materialActionsVisible = canWrite && pane === "materials" && page !== "project-management" && selectedAssets.length > 0;
  const transitionKey = `${rootPage}|${selected}|${page}|${pane}|${view}`;
  const transitionDepth = view === "admin" ? 1 : page ? 2 : selected ? 1 : 0;

  if (!sessionReady) return platform === "web" ? <StartupSplash /> : null;

  if (!token) {
    const codePurpose = authMode === "reset" ? "reset" : "login";
    const visibleCodeFeedback = codeFeedback && codeFeedback.email === authEmail.trim() && codeFeedback.purpose === codePurpose ? codeFeedback : null;
    const codeHint = visibleCodeFeedback && visibleCodeFeedback.tone === "accepted"
      ? <p className="auth-hint" role="status">验证码请求已受理，请留意邮箱。</p>
      : null;
    const sendFailure = visibleCodeFeedback && visibleCodeFeedback.tone === "failed" ? visibleCodeFeedback.message : "";
    const feedbackText = sendFailure || message;
    const feedback = feedbackText ? <p className="error auth-feedback" role="alert">{feedbackText}</p> : null;
    const sendLabel = codePending ? "发送中…" : codeCooldown > 0 ? `${codeCooldown} 秒后重发` : "发送验证码";
    const authBusy = authPending || codePending;
    const authSubmit = authMode === "login" ? login : authMode === "code" ? loginWithCode : authMode === "reset" ? resetPassword : register;
    const submitLabel = authMode === "reset" ? "重置并登录" : authMode === "register" ? "创建账号" : "登录";
    const passwordLabel = authMode === "reset" ? "新密码" : "密码";
    const confirmLabel = authMode === "reset" ? "确认新密码" : "确认密码";
    // The send button stays outside the label so the input's accessible name is just 验证码.
    const codeField = (
      <div className="auth-field">
        <label htmlFor="auth-code">验证码</label>
        <div className="code-row">
          <input id="auth-code" name="code" type="text" inputMode="numeric" autoComplete="one-time-code" pattern="\d{6}" maxLength={6} required placeholder="6 位数字" value={authCode} onChange={(event) => setAuthCode(event.target.value.replace(/\D/g, "").slice(0, 6))} />
          <button type="button" className="code-send" disabled={codePending || codeCooldown > 0 || authPending} onClick={() => { void sendAuthCode(); }}>{sendLabel}</button>
        </div>
        {codeHint}
      </div>
    );
    const emailField = (
      <div className="auth-field">
        <label htmlFor="auth-email">邮箱</label>
        <input id="auth-email" name="email" type="email" required autoComplete="email" value={authEmail} onChange={(event) => changeAuthEmail(event.target.value)} />
      </div>
    );
    const passwordField = (
      label: string,
      autoComplete: "current-password" | "new-password",
      requireLength: boolean,
      options?: { labelAction?: ReactNode; describedBy?: string; showHint?: boolean },
    ) => (
      <div className="auth-field">
        {options?.labelAction ? (
          <div className="auth-label-row">
            <label htmlFor="auth-password">{label}</label>
            {options.labelAction}
          </div>
        ) : <label htmlFor="auth-password">{label}</label>}
        <div className="password-input">
          <input id="auth-password" name="password" type={showPassword ? "text" : "password"} required minLength={requireLength ? 12 : undefined} autoComplete={autoComplete} aria-describedby={requireLength ? options?.describedBy ?? "auth-password-hint" : undefined} value={authPassword} onChange={(event) => setAuthPassword(event.target.value)} />
          <button type="button" className="password-toggle-btn" aria-controls="auth-password" aria-label={showPassword ? "隐藏密码" : "显示密码"} onClick={() => setShowPassword((value) => !value)}><EyeIcon off={showPassword} /></button>
        </div>
        {requireLength && options?.showHint !== false ? <p id="auth-password-hint" className="field-hint">至少 12 位。</p> : null}
      </div>
    );
    const confirmField = (label: string, describedBy?: string) => (
      <div className="auth-field">
        <label htmlFor="auth-confirm">{label}</label>
        <input id="auth-confirm" name="confirm" type="password" required minLength={12} autoComplete="new-password" aria-describedby={describedBy} value={authConfirm} onChange={(event) => setAuthConfirm(event.target.value)} />
      </div>
    );
    const forgotPassword = (
      <button type="button" className="text-action auth-label-action" disabled={authBusy} onClick={() => switchAuthMode("reset")}>忘记密码</button>
    );
    return (
      <main className="login-shell">
        <div className="login-stack">
          <div className="login-brand">
            <span className="login-brand-mark" aria-hidden="true"><BrandMark size={24} /></span>
            <span>ReScene</span>
          </div>
          <section className="login-card" aria-labelledby="auth-heading">
            <header className="login-card-header">
              <h1 id="auth-heading" ref={authHeadingRef} tabIndex={-1}>{AUTH_TITLES[authMode]}</h1>
              <p className="login-card-description">{AUTH_DESCRIPTIONS[authMode]}</p>
            </header>
            <form className="login-form" onSubmit={authSubmit}>
              {authMode === "login" ? (
                <>
                  <button type="button" className="auth-outline" disabled={authBusy} onClick={() => switchAuthMode("code")}>使用邮箱验证码登录</button>
                  <div className="auth-separator"><span>或使用密码登录</span></div>
                </>
              ) : null}
              <div className="auth-fields">
                {authMode === "login" ? (
                  <div className="auth-field">
                    <label htmlFor="auth-identifier">邮箱或用户名</label>
                    <input id="auth-identifier" name="identifier" type="text" required autoComplete="username" autoCapitalize="off" autoCorrect="off" value={authIdentifier} onChange={(event) => setAuthIdentifier(event.target.value)} />
                  </div>
                ) : emailField}
                {authMode === "code" || authMode === "reset" ? codeField : null}
                {authMode === "register" ? (
                  <div className="auth-field">
                    <div className="auth-passwords">
                      {passwordField(passwordLabel, "new-password", true, { describedBy: "auth-password-hint", showHint: false })}
                      {confirmField(confirmLabel, "auth-password-hint")}
                    </div>
                    <p id="auth-password-hint" className="field-hint">至少 12 位。</p>
                  </div>
                ) : authMode !== "code" ? (
                  passwordField(passwordLabel, authMode === "login" ? "current-password" : "new-password", authMode !== "login", authMode === "login" ? { labelAction: forgotPassword } : undefined)
                ) : null}
                {authMode === "reset" ? confirmField(confirmLabel) : null}
              </div>
              {feedback}
              <button type="submit" className="auth-submit" disabled={authBusy}>{authPending ? "请稍候…" : submitLabel}</button>
              <div className="auth-switch">
                {authMode === "login" ? (
                  <><span>还没有账号？</span><button type="button" className="text-action" disabled={authBusy} onClick={() => switchAuthMode("register")}>注册账号</button></>
                ) : authMode === "register" ? (
                  <><span>已有账号？</span><button type="button" className="text-action" disabled={authBusy} onClick={() => switchAuthMode("login")}>返回登录</button></>
                ) : (
                  <button type="button" className="text-action" disabled={authBusy} onClick={() => switchAuthMode("login")}>{authMode === "code" ? "使用密码登录" : "返回登录"}</button>
                )}
              </div>
            </form>
          </section>
        </div>
      </main>
    );
  }

  const breadcrumbs: { label: string; onClick?: () => void }[] = [];
  if (view === "admin") {
    breadcrumbs.push({ label: "设置", onClick: () => setView("project") }, { label: "管理控制台" });
  } else if (rootPage === "notifications") {
    breadcrumbs.push({ label: "通知" });
    if (notifyItem) breadcrumbs.push({ label: notifyItem.title });
  } else if (rootPage === "settings") {
    breadcrumbs.push({ label: "设置" });
  } else if (detail) {
    breadcrumbs.push({ label: "项目", onClick: () => selectProject("") });
    breadcrumbs.push({ label: detail.name, onClick: page ? () => setPage("") : undefined });
    if (page) breadcrumbs.push({ label: PAGE_LABELS[page] });
  } else if (page === "new-project" || page === "claim-invite") {
    breadcrumbs.push({ label: "项目", onClick: () => { selectProject(""); goRoot("projects"); } }, { label: PAGE_LABELS[page] });
  } else {
    breadcrumbs.push({ label: "项目列表" });
  }

  const memberSection = (
    <div className="management-section">
      <h2>成员（{members.length}）</h2>
      {members.map((member) => (
        <div className="member-row" key={member.user_id}>
          <span>{member.email}</span>
          {member.role === "owner" ? <span>owner</span> : canManage ? (
            <>
              <select aria-label={`${member.email} 的角色`} value={member.role} onChange={(event) => { const role = event.target.value as MemberRole; runAction(async () => { await client.updateMemberRole(selected, member.user_id, role); setMembers(await client.listMembers(selected)); }); }}>
                <option value="member">member</option>
                <option value="viewer">viewer</option>
              </select>
              <button type="button" onClick={() => void removeMember(member)}>移除</button>
            </>
          ) : <span>{member.role}</span>}
        </div>
      ))}
      {invitations.length > 0 && <p className="muted">待接受邀请（{invitations.length}）</p>}
      {invitations.map((invite) => (
        <div className="member-row" key={invite.id}>
          <span>{invite.email}</span>
          <span>{invite.role}</span>
          <button type="button" onClick={() => runAction(async () => {
            await client.revokeInvitation(selected, invite.id);
            setIssuedInvitation((current) => current?.projectId === selected && current.email === invite.email ? null : current);
            setInvitations(await client.listInvitations(selected));
          })}>撤销</button>
        </div>
      ))}
      {canManage && (
        <form onSubmit={(event) => void issueInvitation(event)}>
          <label>成员邮箱<input name="email" type="email" required /></label>
          <label>角色<select name="role"><option value="member">member</option><option value="viewer">viewer</option></select></label>
          <button type="submit" disabled={issuingInvitation}>{issuingInvitation ? "正在签发…" : "签发邀请"}</button>
        </form>
      )}
      {canManage && issuedInvitation?.projectId === selected && (
        <div role="status">
          <p>请将领取码交给 {issuedInvitation.email}。领取码 7 天内有效，仅可使用一次。</p>
          <label>新邀请领取码<input value={issuedInvitation.code} readOnly onFocus={(event) => event.currentTarget.select()} /></label>
        </div>
      )}
    </div>
  );
  const projectSettingsSection = canManage ? (
    <div className="management-section">
      <h2>项目设置</h2>
      <form onSubmit={(event) => { event.preventDefault(); const data = new FormData(event.currentTarget); runAction(async () => { const name = String(data.get("name")).trim(); if (!name) throw new Error("请输入项目名称"); await client.updateProject(selected, name); await refresh(); }); }}>
        <label>项目名称<input name="name" defaultValue={detail?.name} key={detail?.id + (detail?.name ?? "")} required /></label>
        <button type="submit" className="primary">重命名</button>
      </form>
      <button className="danger"
        disabled={detail?.has_active_jobs}
        title={detail?.has_active_jobs ? "存在进行中的任务，需先取消" : undefined}
        onClick={() => void deleteProject()}
      >删除项目</button>
    </div>
  ) : null;
  const auditSection = canManage ? (
    <div className="management-section">
      <h2>审计记录</h2>
      <button type="button" onClick={() => runAction(async () => setAudit((await client.listProjectAudit(selected)).items))}>加载审计记录</button>
      <ol className="audit">{audit.map((entry) => <li key={entry.id}>{new Date(entry.created_at).toLocaleString()} · {entry.actor_email ?? "系统"} · {entry.action}{entry.project_name ? ` · ${entry.project_name}` : ""}</li>)}</ol>
    </div>
  ) : null;

  return (
    <main ref={shellRef} className={`shell${sidebarCollapsed ? " sidebar-collapsed" : ""}`} data-keyboard={keyboardOpen ? "open" : "closed"} data-tabbar={tabbarVisible ? "visible" : "hidden"}>
      <aside ref={asideRef} className="app-sidebar">
        <div className="sidebar-brand">
          <span className="mark"><BrandMark size={24} /></span>
          <div className="sidebar-brand-text">
            <strong>ReScene</strong>
            <span>三维重建工作台</span>
          </div>
          {!narrow && (
            <button type="button" className="sidebar-toggle" aria-label={sidebarCollapsed ? "展开侧边栏" : "收起侧边栏"} aria-expanded={!sidebarCollapsed}
              title={sidebarCollapsed ? "展开侧边栏" : "收起侧边栏"} onClick={toggleSidebar}>
              <NavIcon name={sidebarCollapsed ? "expand" : "collapse"} />
            </button>
          )}
        </div>
        <nav ref={tabBarRef} className="sidebar-nav" aria-label="主导航">
          <button type="button" className="sidebar-link" aria-current={rootPage === "projects" && view !== "admin" ? "page" : undefined}
            title="项目列表" onClick={() => { selectProject(""); goRoot("projects"); }}>
            <NavIcon name="projects" /><span className="sidebar-label">项目列表</span>
          </button>
          <button type="button" className="sidebar-link" aria-current={rootPage === "notifications" ? "page" : undefined}
            aria-label={`通知${unread > 0 ? `（${unread}）` : ""}`} title="通知" onClick={() => { goRoot("notifications"); }}>
            <NavIcon name="bell" /><span className="sidebar-label">通知</span>{unread > 0 ? <span className="badge">{unread}</span> : null}
          </button>
          <button type="button" className="sidebar-link" aria-current={rootPage === "settings" ? "page" : undefined}
            title="设置" onClick={() => { goRoot("settings"); }}>
            <NavIcon name="settings" /><span className="sidebar-label">设置</span>
          </button>
          {me?.is_admin ? (
            <button type="button" className="sidebar-link nav-admin" aria-current={view === "admin" ? "page" : undefined}
              title="管理控制台" onClick={() => { setView("admin"); }}>
              <NavIcon name="shield" /><span className="sidebar-label">管理控制台</span>
            </button>
          ) : null}
        </nav>
        {sidebarProjects.length > 0 && <nav className="sidebar-projects" aria-label="项目快捷列表">
          <h2>项目</h2>
          <ul>
            {sidebarProjects.map(project => <li key={project.id}><button type="button" aria-label={`打开项目：${project.name}`}
              aria-current={selected === project.id && rootPage === "projects" ? "page" : undefined}
              title={project.name} onClick={() => { goRoot("projects"); selectProject(project.id); }}>{project.name}</button></li>)}
          </ul>
        </nav>}
        {me && (
          <div className="sidebar-account">
            <button type="button" className="sidebar-user" aria-haspopup="menu" aria-expanded={accountMenuOpen}
              onClick={() => setAccountMenuOpen((current) => !current)}>
              <span className="sidebar-avatar" aria-hidden="true">{(me.username || me.email).slice(0, 1).toUpperCase()}</span>
              <span className="sidebar-user-text">
                <strong title={me.email}>{me.username || "账户"}</strong>
                <span>账户菜单</span>
              </span>
              <span className="sidebar-user-more" aria-hidden="true">···</span>
            </button>
            {accountMenuOpen && (
              <div className="sidebar-menu" role="menu" aria-label="账户菜单">
                <p className="sidebar-menu-email">{me.email}</p>
                <button type="button" role="menuitem" onClick={() => { setAccountMenuOpen(false); goRoot("settings"); }}>设置</button>
                {me.is_admin ? <button type="button" role="menuitem" onClick={() => { setAccountMenuOpen(false); setView("admin"); }}>管理控制台</button> : null}
                <button type="button" role="menuitem" className="signout" onClick={() => { setAccountMenuOpen(false); runAction(signOut); }}>退出登录</button>
              </div>
            )}
          </div>
        )}
      </aside>
      <section className="workspace">
        <header className="topbar">
          <nav className="breadcrumb" aria-label="面包屑">
            <ol>
              {breadcrumbs.map((crumb, index) => {
                const current = index === breadcrumbs.length - 1;
                return <li key={`${crumb.label}-${index}`} aria-current={current ? "page" : undefined}>
                  {crumb.onClick && !current ? <button type="button" onClick={crumb.onClick}>{crumb.label}</button> : <span>{crumb.label}</span>}
                </li>;
              })}
            </ol>
          </nav>
          <div className="topbar-actions">
            {appearanceVerified && view !== "admin" && <button className="quick-open" type="button" aria-haspopup="dialog"
              onClick={event => openQuickActions(event.currentTarget)}>{QUICK_ACTION_COPY.title}</button>}
          </div>
        </header>
        <div className="workspace-inner">
        <Transition transitionKey={transitionKey} depth={transitionDepth} className="view-transition" slide={!(narrow && materialActionsVisible)}>
        {view === "admin" ? (
          <AdminConsole client={client} onMessage={setMessage} />
        ) : (
          <>
            {!navigatorOnline && <p className="offline-banner" role="alert">网络已断开：恢复连接后可继续上传、查询任务和查看结果。</p>}
            {rootPage === "notifications" ? (
              <section className="panel notify">
                {notifyItem ? (
                  <>
                    <header className="page-header"><button type="button" onClick={() => setNotifyItem(null)}>← 返回通知</button><h1 tabIndex={-1}>{notifyItem.title}</h1></header>
                    <p className="muted">{notifyItem.announcement_level ? `${ANNOUNCEMENT_LEVEL_LABELS[notifyItem.announcement_level]}公告` : NOTIFICATION_KIND_LABELS[notifyItem.kind as NotificationKind] ?? notifyItem.kind} · {new Date(notifyItem.created_at).toLocaleString()}</p>
                    {notifyItem.body && <p className="notify-body">{notifyItem.body}</p>}
                    {!notifyItem.read_at && <button type="button" disabled={notifyMarking} onClick={() => void markNotifications([notifyItem.id])}>标记已读</button>}
                    {notifyItem.project_id && <button type="button" onClick={() => openNotifiedProject(notifyItem)}>{notifyItem.job_id ? "查看任务" : "打开项目"}</button>}
                  </>
                ) : <>
                <header className="page-header">{detail && <button type="button" onClick={() => goRoot("projects")}>返回项目</button>}<div className="page-heading"><h1 tabIndex={-1}>通知</h1><p className="muted page-description">任务结果与系统公告会集中显示在这里。</p></div></header>
                <div className="notify-tools">
                  <button type="button" disabled={notifyMarking || unread === 0} onClick={() => void markNotifications()}>标记所有可见未读</button>
                  <div className="notify-filter" role="tablist" aria-label="通知筛选">
                    <button type="button" role="tab" aria-selected={notifyFilter === "unread"} className={notifyFilter === "unread" ? "active" : ""} onClick={() => filterNotifications("unread", notifyKind)}>未读</button>
                    <button type="button" role="tab" aria-selected={notifyFilter === "all"} className={notifyFilter === "all" ? "active" : ""} onClick={() => filterNotifications("all", notifyKind)}>全部</button>
                  </div>
                </div>
                <div className="notify-kind-filter" role="tablist" aria-label="通知类型">
                  {NOTIFY_KIND_OPTIONS.map((option) => (
                    <button key={option.key} type="button" role="tab" aria-selected={notifyKind === option.key} className={notifyKind === option.key ? "active" : ""} onClick={() => filterNotifications(notifyFilter, option.key)}>
                      {option.label}
                    </button>
                  ))}
                </div>
                {notifyError && <p role="alert">{notifyError.message} <button type="button" onClick={() => void loadNotifications(notifyFilter, notifyError.offset)}>重试</button></p>}
                {notifications.length === 0 ? (notifyError ? null : <p className="muted" role="status">{notifyLoading || !notifyLoaded.current ? "正在加载通知…" : "暂无通知"}</p>) : (
                  <ul aria-label="通知列表">
                    {notifications.map((item) => {
                      const kindLabel = NOTIFICATION_KIND_LABELS[item.kind as NotificationKind] ?? item.kind;
                      const levelLabel = item.kind === "announcement" && item.announcement_level ? ANNOUNCEMENT_LEVEL_LABELS[item.announcement_level] : null;
                      return (
                        <li key={item.id} className={item.read_at === null ? "unread" : undefined}>
                          <span className="notify-dot" aria-hidden="true" />
                          <button type="button" onClick={() => {
                            setNotifyItem(item);
                            if (!item.read_at) void markNotifications([item.id]);
                          }}>
                            <small className="notify-kind">{levelLabel ? `${levelLabel}公告` : kindLabel}</small>
                            <strong>{item.title}</strong>
                            <small>{new Date(item.created_at).toLocaleString()}</small>
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                )}
                {notifyHasMore && <button type="button" className="notify-more" disabled={notifyLoading || notifyMarking} onClick={() => void loadNotifications(notifyFilter, notifyOffset + NOTIFY_PAGE_SIZE)}>加载更多</button>}
                </>}
              </section>
            ) : rootPage === "settings" ? (
              <SettingsView
                key={settingsVisit}
                client={client}
                user={me}
                category={settingsCategory}
                onCategoryChange={setSettingsCategory}
                onUserUpdate={setMe}
                onMessage={setMessage}
                onChangePassword={changePassword}
                onSignOut={() => runAction(signOut)}
                onReturnToProject={selected ? () => goRoot("projects") : undefined}
                isAdmin={Boolean(me?.is_admin)}
                onOpenAdmin={() => setView("admin")}
                appearance={effectiveAppearance}
                dark={effectiveDark}
                onAppearanceChange={changeAppearance}
                appVersion={appVersion}
              />
            ) : page === "new-project" || page === "claim-invite" ? (
              <section className="panel form-page">
                <button type="button" className="back-link" onClick={() => { selectProject(""); goRoot("projects"); }}>← 返回项目列表</button>
                <header className="page-heading">
                  <h1 tabIndex={-1}>{page === "new-project" ? "新建项目" : "领取邀请"}</h1>
                  <p className="muted page-description">{page === "new-project" ? "为这次重建命名，随后即可上传素材。" : "输入邀请人提供的领取码加入项目。"}</p>
                </header>
                {page === "new-project" ? <form onSubmit={(event) => { event.preventDefault(); const form = event.currentTarget; runAction(async () => { await createProject(form); setPage(""); }); }}>
                  <label>项目名称<input name="name" required autoFocus /></label>
                  <button type="submit">新建项目</button>
                </form> : <form onSubmit={(event) => { event.preventDefault(); const form = event.currentTarget; runAction(async () => { await acceptInvitation(event); setPage(""); }); }}>
                  <label>领取码<input name="code" autoComplete="off" maxLength={128} required /></label>
                  <button type="submit" disabled={acceptingInvitation}>{acceptingInvitation ? "正在领取…" : "领取邀请"}</button>
                </form>}
              </section>
            ) : !detail ? (
              detailLoading ? (
                <div className="empty loading" role="status"><span className="skeleton skeleton-line" aria-hidden="true" /><h2>正在加载项目…</h2></div>
              ) : detailError ? (
                <div className="empty" role="alert"><h2 tabIndex={-1}>无法打开项目</h2><p>{detailError}</p><button onClick={() => void refresh()}>重试加载</button><button onClick={() => selectProject("")}>返回项目列表</button></div>
              ) : libraryError ? (
                <div className="empty" role="alert"><h2 tabIndex={-1}>无法加载项目</h2><p>{libraryError}</p><button type="button" onClick={() => void refresh()}>重试</button></div>
              ) : !visibleLibrary ? (
                <div className="empty loading" role="status"><span className="skeleton skeleton-line" aria-hidden="true" /><h2>正在加载项目…</h2></div>
              ) : projects.length === 0 ? (
                <section className="project-welcome">
                  <div className="brand"><span className="mark"><BrandMark size={24} /></span><strong>ReScene</strong></div>
                  <h1 tabIndex={-1}>还没有项目</h1>
                  <p>创建项目后即可上传照片或视频。</p>
                  <div className="library-actions">
                    <button type="button" className="primary" onClick={() => goRoot("new-project")}>新建项目</button>
                    <button type="button" onClick={() => goRoot("claim-invite")}>领取邀请</button>
                  </div>
                </section>
              ) : (
                <section className="project-library">
                  <header className="library-toolbar">
                    <div className="library-heading">
                      <h1 tabIndex={-1}>项目列表</h1>
                      <p className="muted page-description">上传素材、提交三维重建，并查看每次任务的成果。</p>
                      <span className="library-count">{projects.length} 个项目</span>
                    </div>
                    <div className="library-actions"><button type="button" className="text-action" onClick={() => goRoot("claim-invite")}>领取邀请</button><button type="button" className="primary" onClick={() => goRoot("new-project")}>新建项目</button></div>
                  </header>
                  <CollectionToolbar
                    searchLabel="搜索项目"
                    search={search}
                    onSearch={(value) => { setSearch(value); setLibraryPage(0); }}
                    filterLabel="筛选"
                    filters={PROJECT_FILTERS}
                    filter={projectFilter}
                    onFilter={(value) => { setProjectFilter(value as ProjectFilter); setLibraryPage(0); }}
                    sortLabel="排序方式"
                    sorts={PROJECT_SORTS}
                    sort={projectPrefs.sort}
                    onSort={(value) => updateProjectPreferences({ ...projectPrefs, sort: value as ProjectSortKey, direction: defaultDirection(PROJECT_SORTS, value) })}
                    direction={projectPrefs.direction}
                    onDirection={() => updateProjectPreferences({ ...projectPrefs, direction: projectPrefs.direction === "asc" ? "desc" : "asc" })}
                    viewLabel="显示方式"
                    views={PROJECT_VIEWS}
                    view={projectPrefs.view}
                    onView={(value) => updateProjectPreferences({ ...projectPrefs, view: value as ProjectView })}
                  />
                  {library.count === 0 ? (
                    <div className="collection-empty">
                      <span>{search.trim() || projectFilter !== "all" ? "没有符合条件的内容。" : "还没有内容。"}</span>
                      {(search.trim() || projectFilter !== "all") && <button type="button" onClick={clearProjectFilters}>清除筛选</button>}
                    </div>
                  ) : projectView === "detail" ? (
                    <ProjectTable client={client} projects={library.items} sort={projectPrefs.sort} direction={projectPrefs.direction}
                      onSort={sortProjectsBy} onOpen={(id) => selectProject(id)} />
                  ) : (
                    <div className="project-gallery" data-view={projectView}>
                      {library.items.map((project) => <ProjectCard key={project.id} client={client} project={project} summary={project}
                        view={projectView} onOpen={() => selectProject(project.id)} />)}
                    </div>
                  )}
                  <p className="collection-footer" aria-live="polite">
                    {collectionSummary(library.count, projects.length, "个项目", projectSortLabel, projectPrefs.direction)}
                  </p>
                  {library.pages > 1 && <nav className="page-controls" aria-label="项目分页">
                    <button type="button" disabled={library.index === 0} onClick={() => setLibraryPage(library.index - 1)}>上一页</button>
                    <span>第 {library.index + 1} / {library.pages} 页</span>
                    <button type="button" disabled={library.index >= library.pages - 1} onClick={() => setLibraryPage(library.index + 1)}>下一页</button>
                  </nav>}
                </section>
              )
            ) : (
              <>
                {!page && <header className="project-header">
                  <button className="back-link" type="button" onClick={() => selectProject("")}>← 项目列表</button>
                  <div className="project-heading">
                    <h1 ref={projectHeadingRef} tabIndex={-1}>{detail.name}</h1>
                    <span className="role-chip" data-role={detail.effective_role}>{ROLE_LABELS[detail.effective_role]}</span>
                  </div>
                  <nav aria-label="项目操作">
                    <button type="button" onClick={() => void refresh()} disabled={detailLoading}>刷新</button>
                    <button type="button" onClick={() => setPage("project-management")}>项目管理</button>
                  </nav>
                </header>}
                {page === "project-management" && <section className="panel management-page">
                  <button type="button" className="back-link" onClick={() => setPage("")}>← 返回项目</button>
                  <header className="page-heading">
                    <h1 tabIndex={-1}>项目管理</h1>
                    <p className="muted page-description">管理项目信息、成员与邀请，并查看审计记录。</p>
                  </header>
                  {projectSettingsSection}
                  {memberSection}
                  {auditSection}
                </section>}
                {staleRefresh && (
                  <div className="offline-banner" role="alert">
                    <strong>刷新失败：显示的是 {formatClock(detailFetchedAt ?? staleRefresh.at)} 的数据。</strong>{" "}
                    <span>{staleRefresh.message}</span>{" "}
                    <button type="button" onClick={() => void refresh()}>重试</button>
                    <button type="button" aria-label="关闭刷新提示" onClick={() => setStaleRefresh(null)}>×</button>
                  </div>
                )}
                {!canWrite && <p>只读访问：您可以查看素材、任务和结果。</p>}
                {!page && <nav className="workspace-panes tabs" aria-label="项目工作区">
                  {PANES.filter((item) => item.key !== "settings" || canManage).map((item) => {
                    const count = item.key === "materials"
                      ? detail.assets.length
                      : item.key === "tasks"
                        ? detail.jobs.length
                        : item.key === "results"
                          ? detail.jobs.filter((job) => job.status === "SUCCEEDED" && job.reconstruction_id).length
                          : item.key === "members" ? members.length : null;
                    return <button type="button" key={item.key} aria-pressed={pane === item.key} onClick={() => setPane(item.key)}>{item.label}{count !== null && <span className="pane-count" aria-hidden="true">{count}</span>}</button>;
                  })}
                </nav>}
                {pageRequest && <p role="status">正在加载第 {pageRequest.stack.length} 页…</p>}
                {failedPage && <p role="alert">无法加载第 {failedPage.stack.length} 页 <button type="button" onClick={() => requestPage(failedPage)}>重试翻页</button></p>}
                {page !== "project-management" && <div className={`workspace-grid pane-${pane}`} aria-busy={detailLoading}>
                  {pane === "materials" && <>
                  {page !== "configure" && <section className="panel upload-panel">
                    <div className="panel-title"><h2 ref={assetHeadingRef} tabIndex={-1}>素材</h2></div>
                    {canWrite && detail.assets.length > 0 ? <div className="selection-tools">
                      <button type="button" onClick={() => chooseAssets(detail.assets, true)}>全选本页图片</button>
                      <button type="button" disabled={!selectedAssets.length} onClick={() => { setSelectedAssets([]); persistSelection(selected, []); }}>清空选择</button>
                      <span aria-live="polite">{(selectionBytes(selectedAssets) / 1024 ** 2).toFixed(1)} MiB</span>
                    </div> : null}
                    {canWrite && (
                      <label className="dropzone" aria-disabled={uploading || imageEditOpen}>
                        <input type="file" multiple aria-label="选择图片或视频" accept=".jpg,.jpeg,.png,.mp4,.mov,.mkv,.avi,.webm,.m4v" disabled={uploading || imageEditOpen} onChange={(event) => {
                          const input = event.currentTarget;
                          const list = input.files ? Array.from(input.files) : [];
                          input.value = "";
                          void upload(selected, list);
                        }} />
                        <strong>{uploading ? "上传中" : "选择图片或视频"}</strong>
                        <small>一组 JPG / PNG 图片或一个视频</small>
                        <small>单文件 ≤ 5 GiB，单任务 ≤ 8 GiB</small>
                      </label>
                    )}
                    {canWrite && <div className="image-edit-entry">
                      <button ref={imageEditTriggerRef} type="button" disabled={uploading || imageEditOpen} onClick={startImageEditPicker}>编辑后上传图片</button>
                      <input ref={attachImageEditInput} type="file" multiple tabIndex={-1} aria-label="选择要编辑的图片" accept=".jpg,.jpeg,.png" disabled={uploading || imageEditOpen} onChange={(event) => {
                        const input = event.currentTarget;
                        const files = input.files ? Array.from(input.files) : [];
                        input.value = "";
                        chooseImageEdit(files);
                      }} />
                    </div>}
                    {imageEditOpen && imageEditSession && <ImageEditPanel key={imageEditSession.id} files={imageEditSession.files} onCancel={() => closeImageEdit()} onHandoff={handoffImageEdit} />}
                    {uploads.map((item, index) => (
                      <UploadRow key={`${index}-${item.name}`} item={item} uploading={uploading}
                        onCancel={() => cancelUpload(selected)} onRetry={() => runAction(() => retryUpload(index))} />
                    ))}
                    {materialError && <p className="error" role="alert">{materialError}</p>}
                    {detail.assets.length > 0 && (
                      <CollectionToolbar
                        searchLabel="搜索文件名"
                        search={assetQuery}
                        onSearch={setAssetQuery}
                        filterLabel="筛选"
                        filters={ASSET_FILTERS}
                        filter={assetFilter}
                        onFilter={(value) => setAssetFilter(value as AssetFilter)}
                        sortLabel="排序方式"
                        sorts={ASSET_SORTS}
                        sort={assetPrefs.sort}
                        onSort={(value) => updateAssetPreferences({ ...assetPrefs, sort: value as AssetSortKey, direction: defaultDirection(ASSET_SORTS, value) })}
                        direction={assetPrefs.direction}
                        onDirection={() => updateAssetPreferences({ ...assetPrefs, direction: assetPrefs.direction === "asc" ? "desc" : "asc" })}
                        viewLabel="显示方式"
                        views={ASSET_VIEWS}
                        view={assetPrefs.view}
                        onView={(value) => updateAssetPreferences({ ...assetPrefs, view: value as AssetView })}
                      />
                    )}
                    {detail.assets.length === 0 ? <p className="muted">暂无素材</p> : arrangedAssets.length === 0 ? (
                      <div className="collection-empty">
                        <span>没有符合条件的内容。</span>
                        <button type="button" onClick={clearAssetFilters}>清除筛选</button>
                      </div>
                    ) : assetPrefs.view === "detail" ? (
                      <div className="collection-table-wrap">
                        <table className="collection-table asset-table">
                          <thead>
                            <tr>
                              <th scope="col" className="check"><span className="visually-hidden">选择</span></th>
                              {ASSET_COLUMNS.map((column) => (
                                <th key={column.key} scope="col" className={column.numeric ? "num" : undefined}
                                  aria-sort={assetPrefs.sort === column.key ? (assetPrefs.direction === "asc" ? "ascending" : "descending") : undefined}>
                                  <button type="button" onClick={() => sortAssetsBy(column.key)}>
                                    {column.label}
                                    {assetPrefs.sort === column.key ? <span aria-hidden="true">{assetPrefs.direction === "asc" ? "↑" : "↓"}</span> : null}
                                  </button>
                                </th>
                              ))}
                              <th scope="col"><span className="visually-hidden">操作</span></th>
                            </tr>
                          </thead>
                          <tbody>
                            {arrangedAssets.map((assetRow) => (
                              <tr key={assetRow.id} data-status={assetRow.status} aria-selected={selectedAssetIds.has(assetRow.id)}>
                                <td className="check">
                                  <input type="checkbox" aria-label={`选择 ${assetRow.filename}`} disabled={!canWrite || assetRow.status !== "READY"} checked={selectedAssetIds.has(assetRow.id)} onChange={() => chooseAssets([assetRow])} />
                                </td>
                                <td>
                                  <span className="collection-name">
                                    <span className="collection-thumb"><AssetPreview client={client} id={assetRow.id} filename={assetRow.filename} ready={assetRow.status === "READY"} /></span>
                                    <span className="asset-name" title={assetRow.filename}>{assetRow.filename}</span>
                                  </span>
                                </td>
                                <td className="num">{(assetRow.size / 1024 / 1024).toFixed(1)} MiB</td>
                                <td>{ASSET_STATUS_LABELS[assetRow.status]}</td>
                                <td>{canWrite && <button type="button" className="asset-delete" aria-label={`删除 ${assetRow.filename}`} disabled={uploading} onClick={() => void removeAsset(assetRow)}>删除</button>}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    ) : assetPrefs.view === "list" ? (
                      <div className="asset-list" role="list">
                        {arrangedAssets.map((assetRow) => (
                          <div className="asset-row asset-row-list" role="listitem" key={assetRow.id} data-status={assetRow.status} data-selected={selectedAssetIds.has(assetRow.id) ? "true" : undefined}>
                            <span className="asset-select">
                              <input type="checkbox" aria-label={`选择 ${assetRow.filename}`} disabled={!canWrite || assetRow.status !== "READY"} checked={selectedAssetIds.has(assetRow.id)} onChange={() => chooseAssets([assetRow])} />
                            </span>
                            <AssetPreview client={client} id={assetRow.id} filename={assetRow.filename} ready={assetRow.status === "READY"} />
                            <span className="asset-list-text">
                              <span className="asset-name" title={assetRow.filename}>{assetRow.filename}</span>
                              <small className="asset-meta">{(assetRow.size / 1024 / 1024).toFixed(1)} MiB · {ASSET_STATUS_LABELS[assetRow.status]}</small>
                            </span>
                            {canWrite && <button type="button" className="asset-delete" aria-label={`删除 ${assetRow.filename}`} disabled={uploading} onClick={() => void removeAsset(assetRow)}>删除</button>}
                          </div>
                        ))}
                      </div>
                    ) : (
                      <div className={`assets asset-grid asset-grid-${assetPrefs.view}`}>
                        {arrangedAssets.map((assetRow) => (
                          <div className="asset-row" key={assetRow.id} data-status={assetRow.status}>
                            <AssetPreview client={client} id={assetRow.id} filename={assetRow.filename} ready={assetRow.status === "READY"} />
                            <label>
                              <input type="checkbox" aria-label={`选择 ${assetRow.filename}`} disabled={!canWrite || assetRow.status !== "READY"} checked={selectedAssetIds.has(assetRow.id)} onChange={() => chooseAssets([assetRow])} />
                              <span className="asset-name" title={assetRow.filename}>{assetRow.filename}</span>
                              <small className="asset-meta">{(assetRow.size / 1024 / 1024).toFixed(1)} MiB · {ASSET_STATUS_LABELS[assetRow.status]}</small>
                            </label>
                            {canWrite && <button type="button" aria-label={`删除 ${assetRow.filename}`} disabled={uploading} onClick={() => void removeAsset(assetRow)}>删除</button>}
                          </div>
                        ))}
                      </div>
                    )}
                    {detail.assets.length > 0 && (
                      <p className="collection-footer" aria-live="polite">
                        {collectionSummary(arrangedAssets.length, detail.assets.length, "张素材", assetSortLabel, assetPrefs.direction)}
                      </p>
                    )}
                    <PageControls label="素材" page={assetPages.length} next={detail.nextAssetCursor} busy={detailLoading} onChange={(cursor) => changePage("assets", cursor)} />
                  </section>}
                  {canWrite && page !== "configure" && selectedAssets.length > 0 && <section ref={materialActionsRef} className="material-actions"><span>已选 {selectedAssets.length} 个 · {(selectionBytes(selectedAssets) / 1024 ** 2).toFixed(1)} MiB</span><button type="button" disabled={uploading} onClick={() => { setMaterialError(""); setPage("configure"); }}>配置重建</button></section>}
                  {page === "configure" && <section className="panel route-panel">
                    <button type="button" onClick={() => setPage("")}>返回素材</button><h1 tabIndex={-1}>配置重建</h1>
                    <div className="panel-title"><h2>重建路线</h2><span>已选 {selectedAssets.length} 个 · {(selectionBytes(selectedAssets) / 1024 ** 2).toFixed(1)} MiB</span></div>
                    <div className="profiles" role="group" aria-label="重建路线">
                      {PROFILES.map((value) => {
                        const option = RECONSTRUCTION_PROFILES[value];
                        return (
                          <button type="button" disabled={!canWrite} aria-pressed={profile === value} className={profile === value ? "active" : ""} key={value} onClick={() => setProfile(value)}>
                            <strong>{option.title}</strong><span>{value.toUpperCase()} · ≤ {option.frames} 帧</span>
                            <small>{option.description}</small>
                          </button>
                        );
                      })}
                    </div>
                    {(!canWrite || !selectedAssets.length) && <p role="alert">{!canWrite ? "当前账号对该项目没有提交权限。" : "所选素材已不可用，请返回素材重新选择。"}</p>}
                    <p className="muted route-note">{online === true ? "计算节点在线" : online === false ? "计算节点离线，提交后排队" : "计算节点状态未知"}</p>
                    {materialError && <p className="error" role="alert">{materialError}</p>}
                  </section>}
                  {page === "configure" && selectedAssets.length > 0 && <section ref={materialActionsRef} className="material-actions"><span>已选 {selectedAssets.length} 个 · {(selectionBytes(selectedAssets) / 1024 ** 2).toFixed(1)} MiB</span><button type="button" disabled={creating || uploading || !canWrite} onClick={() => { setMaterialError(""); void createJob().catch((error: unknown) => { if (error instanceof ResceneApiError && error.status === 401) expire(); else setMaterialError(explainError(error, "操作失败")); }); }}>{creating ? "正在创建…" : "开始重建"}</button></section>}
                  </>}
                  {(pane === "tasks" || pane === "results") && <section className="panel status-panel">
                    {!page && <>
                      <div className="panel-title"><h2 ref={jobHeadingRef} tabIndex={-1}>{pane === "results" ? "结果" : "任务"}</h2></div>
                      {pane === "results" && <p className="muted">结果按任务页显示，选择已完成的任务查看成果。</p>}
                      {(pane === "results" ? detail.jobs.filter((job) => job.status === "SUCCEEDED" && job.reconstruction_id) : detail.jobs).length > 0 && (
                        <div className="job-list-head" aria-hidden="true"><span>状态</span><span>路线</span><span>开始时间</span><span>进度</span><span /></div>
                      )}
                      {(pane === "results" ? detail.jobs.filter((job) => job.status === "SUCCEEDED" && job.reconstruction_id) : detail.jobs).map((job) => <button type="button" className="job-row" key={job.id} onClick={() => { selectJob(job.id); setResultOrigin(pane === "results" ? "results" : "job"); setPage(pane === "results" ? "result" : "job"); }}>
                        <span className="status-chip" data-status={job.status}>{JOB_STATUS_LABELS[job.status]}</span>
                        <span className="job-route">{RECONSTRUCTION_PROFILES[job.profile].title}</span>
                        <span className="job-time">{new Date(job.created_at).toLocaleString()}</span>
                        <span className="job-progress" aria-hidden="true">{Math.round(job.progress * 100)}%</span>
                        <span className="job-link" aria-hidden="true">{pane === "results" ? "查看结果" : "查看"}</span>
                      </button>)}
                      {pane === "results" && !detail.jobs.some((job) => job.status === "SUCCEEDED" && job.reconstruction_id) && <p>本页暂无重建结果 <button type="button" onClick={() => setPane("tasks")}>查看任务</button></p>}
                      {pane === "tasks" && detail.jobs.length === 0 && <div className="collection-empty">
                        <p>还没有任务。</p>
                        {canWrite && <button type="button" onClick={() => setPane("materials")}>去选择素材</button>}
                      </div>}
                      <PageControls label="任务" page={jobPages.length} next={detail.nextJobCursor} busy={detailLoading} onChange={(cursor) => changePage("jobs", cursor)} />
                    </>}
                    {page && latest ? (
                      <>
                        <header className="page-header"><button type="button" onClick={backFromPage}>{pageBackLabel}</button><h1 tabIndex={-1}>{page === "job" ? "任务详情" : page === "job-logs" ? "运行日志" : page === "result" ? "成果详情" : page === "downloads" ? "下载与校验" : "分享管理"}</h1></header>
                        {page === "job" && <div className="job-summary">
                        <section className="job-status-block" aria-label="任务状态">
                          <div className="job-summary-head">
                            <div>
                              <span className="status-chip job-state" data-status={latest.status}>{JOB_STATUS_LABELS[latest.status]}{latest.cancel_requested ? " · 已请求取消" : ""}</span>
                              <h2>{RECONSTRUCTION_PROFILES[latest.profile].title}任务</h2>
                              {latest.status === "CANCELLED" || latest.status === "FAILED"
                                ? <p className="muted">{latest.status === "CANCELLED" ? "任务已取消，未完成的阶段不会再更新。" : "任务未完成，阶段记录停在失败前的进度。"}</p>
                                : <p className="muted">{stageLabel(latest.current_stage)} · {Math.round(latest.progress * 100)}%{latest.attempt > 0 ? ` · 第 ${latest.attempt} 次尝试` : ""}</p>}
                            </div>
                          </div>
                          {latest.status !== "CANCELLED" && latest.status !== "FAILED" && <div className="bar" role="progressbar" aria-label="任务进度" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(latest.progress * 100)}><i style={{ transform: `scaleX(${Math.min(1, Math.max(0, latest.progress))})` }} /></div>}
                          <div className="job-facts">
                            {startedAt && <p className="muted job-fact">开始时间：{startedAt}</p>}
                            {finishedAt && <p className="muted job-fact">结束时间：{finishedAt}</p>}
                            {latest.status === "QUEUED" ? <p className="muted job-fact">{queuedJobHint(online)}</p> : null}
                          </div>
                        </section>
                        {latest.status === "FAILED" && (latest.error_code || latest.error_message) && (
                          <section className="alert alert-danger job-error" aria-label="任务失败原因">
                            <p role="status">{jobErrorHint(latest.error_code) || "任务失败。请打开运行日志查看详情。"}</p>
                            {latest.error_message ? (
                              <details className="error-detail">
                                <summary>技术详情</summary>
                                <pre className="raw-detail" aria-label="计算节点返回的原始信息"><code>{latest.error_message}</code></pre>
                              </details>
                            ) : null}
                          </section>
                        )}
                        <div className="job-actions">
                          <button type="button" className="text-action" onClick={() => setPage("job-logs")}>查看运行日志</button>
                          {canWrite && ACTIVE[latest.status] && <button className="task-action danger" disabled={latest.cancel_requested} onClick={() => runAction(async () => { setLiveJob(await client.cancelJob(latest.id)); await refresh(); })}>取消任务</button>}
                          {canWrite && latest.error_code === "INVALID_INPUT" && <button className="task-action" onClick={() => setPane("materials")}>更换素材</button>}
                          {canWrite && canRetryJob(latest) && <button className="task-action" onClick={() => runAction(async () => { setLiveJob(await client.retryJob(latest.id)); await refresh(); })}>重试任务</button>}
                          {reconstructionId && <button className="primary" onClick={() => { setResultOrigin("job"); setPage("result"); }}>查看结果</button>}
                        </div>
                        <details className="stage-card">
                          <summary>阶段记录</summary>
                          {timeline.length === 0 ? <p className="muted">阶段记录将在任务开始后显示。</p> : (
                            <ol className="timeline stage-stepper">
                              {timeline.map((row, index) => (
                                <li key={row.key} data-status={row.status.toUpperCase()}>
                                  <span className="stage-marker" aria-hidden="true">{index + 1}</span>
                                  <div className="stage-body">
                                    <div className="stage-head">
                                      <strong>{stageLabel(row.stage)}</strong>
                                      <span className="status-chip" data-status={row.status.toUpperCase()}>{stageStatusLabel(row.status)}</span>
                                      <small className="stage-progress">{Math.round(row.progress * 100)}%</small>
                                    </div>
                                    {row.stage !== "queued" && row.message ? <p className="muted">{row.message}</p> : null}
                                    {Object.keys(row.metrics).length > 0 && (
                                      <dl className="stage-metrics-list">
                                        {Object.entries(row.metrics).map(([key, value]) => (
                                          <div key={key}><dt>{key}</dt><dd>{metricText(value)}</dd></div>
                                        ))}
                                      </dl>
                                    )}
                                  </div>
                                </li>
                              ))}
                            </ol>
                          )}
                        </details>
                        </div>}
                        {page === "job-logs" && <>
                          <label className="log-filter">级别<select value={logLevel} onChange={(event) => setLogLevel(event.target.value as LogLevel)}><option value="">全部</option><option value="debug">调试</option><option value="info">信息</option><option value="warning">警告</option><option value="error">错误</option></select></label>
                          {logError && <p role="alert">{logError.message} <button type="button" onClick={() => { if (logError.earlier) void loadEarlierLogs(); else pollLogs.current?.(); }}>重试</button></p>}
                          {logs.length === 0 ? (!logError && <p className="muted" role="status">{logsLoading ? "正在加载运行日志…" : "暂无运行日志"}</p>) : (
                            <ol className="log-list">
                              {logs.map((line) => <li key={line.id} data-level={line.level.toLowerCase()}><code className="log-line">{new Date(line.created_at).toLocaleTimeString()} · {line.attempt == null ? "轮次未知" : `第 ${line.attempt} 轮`} · {line.level.toUpperCase()} · {line.message}</code></li>)}
                            </ol>
                          )}
                          {logs.length > 0 && !logEarlierDone && <button disabled={loadingEarlierJob === latest.id} onClick={() => void loadEarlierLogs()}>{loadingEarlierJob === latest.id ? "正在加载…" : "加载更早"}</button>}
                        </>}
                        {page === "result" && (reconstructionId ? <>
                          <div className="scene-tools" role="group" aria-label="场景操作">
                            <button className="primary" onClick={() => runAction(() => openScene(reconstructionId))}>打开三维场景</button>
                            <button onClick={() => runAction(() => copy(`${webBaseUrl.replace(/\/$/, "")}/viewer?reconstruction=${encodeURIComponent(reconstructionId)}`))}>复制 Viewer 链接</button>
                          </div>
                          <button type="button" onClick={() => setPage("downloads")}>下载与校验</button>
                          {canWrite && <button type="button" onClick={() => setPage("shares")}>分享管理</button>}
                        </> : <p className="result-panel muted">该任务暂无重建结果</p>)}
                        {page === "downloads" && (
                            <section className="result-downloads" aria-label="产物下载">
                              <div className="download-heading">
                                <h3>产物下载</h3>
                                <button onClick={() => runAction(() => refreshArtifacts(reconstructionId))}>刷新产物链接</button>
                              </div>
                              <ul className="artifact-list">
                                {artifacts.map((item) => (
                                  <li key={item.kind}>
                                    <div className="artifact-meta">
                                      <strong>{item.kind.toUpperCase()}</strong>
                                      {item.size != null && <small>{formatArtifactSize(item.size)}</small>}
                                    </div>
                                    <a href={item.url} aria-label={`${item.kind.toUpperCase()} 下载`} target="_blank" rel="noreferrer" download>下载</a>
                                    {item.kind === "ply" && <button type="button" onClick={() => runAction(() => openScene(reconstructionId, "ply"))}>打开 PLY 场景</button>}
                                  </li>
                                ))}
                              </ul>
                              {artifacts.some((item) => item.sha256) && <details>
                                <summary>校验值（SHA-256）</summary>
                                <dl className="artifact-digests">
                                  {artifacts.filter((item) => item.sha256).map((item) => (
                                    <div key={item.kind}><dt>{item.kind.toUpperCase()}</dt><dd><code>{item.sha256}</code></dd></div>
                                  ))}
                                </dl>
                              </details>}
                            </section>
                        )}
                        {page === "shares" && canWrite && reconstructionId && (
                              <div className="result-sharing">
                                <div className="share-tools">
                                <label>到期<select value={sharePreset} onChange={(event) => setSharePreset(event.target.value as SharePreset)}>{SHARE_PRESETS.map((preset) => <option key={preset.value} value={preset.value}>{preset.label}</option>)}</select></label>
                                <button onClick={() => runShareAction(reconstructionId, async () => {
                                  const id = reconstructionId;
                                  const preset = SHARE_PRESETS.find((item) => item.value === sharePreset);
                                  const expiresAt = preset?.ms ? new Date(Date.now() + preset.ms).toISOString() : null;
                                  const share = await client.createShare(id, expiresAt);
                                  if (activeReconstruction.current !== id) return;
                                  setCreatedShare({ reconstructionId: id, link: `${webBaseUrl.replace(/\/$/, "")}/share/${encodeURIComponent(share.token)}`, token: share.token });
                                  await loadShares(id);
                                })}>创建分享</button>
                                </div>
                                {activeCreatedShare && (
                                  <div className="created-share">
                                    <label>新分享链接<input readOnly value={activeCreatedShare.link} /></label>
                                    <div className="share-tools">
                                      <button onClick={() => runAction(() => copy(activeCreatedShare.link))}>复制分享链接</button>
                                      {typeof navigator !== "undefined" && typeof navigator.share === "function" ? <button onClick={() => runAction(() => shareLink(activeCreatedShare.link))}>系统分享</button> : null}
                                    </div>
                                  </div>
                                )}
                                {activeCreatedShare && <img className="qr" alt="分享二维码" width={160} height={160} src={client.shareQrUrl(activeCreatedShare.token)} />}
                                <ul className="artifact-list">
                                  {shares.filter((share) => !share.revoked_at).map((share) => (
                                  <li key={share.id}>
                                    <div className="artifact-meta"><strong>{share.id.slice(0, 8)}</strong><small>{share.expires_at ? `到期 ${new Date(share.expires_at).toLocaleString()}` : "永不过期"}</small></div>
                                      <button type="button" onClick={() => void revokeShare(share)}>撤销</button>
                                  </li>
                                  ))}
                                </ul>
                                {shares.some((share) => share.revoked_at) && <details className="revoked-shares">
                                  <summary>已撤销的链接</summary>
                                  <ul>{shares.map((share) => share.revoked_at ? (
                                    <li key={share.id}>{share.id.slice(0, 8)} · {new Date(share.revoked_at).toLocaleString()}</li>
                                  ) : null)}</ul>
                                </details>}
                              </div>
                        )}
                      </>
                    ) : <p className="muted">请选择一个任务。</p>}
                  </section>}
                  {pane === "members" && <section className="panel management-page">{memberSection}</section>}
                  {pane === "settings" && canManage && <section className="panel management-page">{projectSettingsSection}{auditSection}</section>}
                </div>}
                {scene && artifact && (
                  <dialog ref={sceneDialog} className="scene" data-layout={sceneNarrow ? "sheet" : "panel"} aria-label="场景查看器"
                    onCancel={(event) => { event.preventDefault(); closeScene(); }}>
                    {sceneNarrow ? <div className="sheet-grab" aria-hidden="true" {...sceneDrag} /> : null}
                    <div className="scene-panel">
                      <Viewer
                        src={artifact.url}
                        artifactKind={artifact.kind}
                        reconstructionId={scene.reconstructionId}
                        sha256={artifact.sha256 ?? undefined}
                        size={artifact.size ?? undefined}
                        keyboardControls
                        onStatus={(status, statusDetail) => setViewerStatus(statusDetail ?? (status === "ready" ? "" : status === "loading" ? "正在加载场景" : "场景加载失败"))}
                        onRetry={() => runAction(() => openScene(scene.reconstructionId, scene.kind))}
                      />
                    </div>
                    <div className="scene-actions">
                      <a href={artifact.url} download target="_blank" rel="noreferrer">下载 {artifact.kind.toUpperCase()}</a>
                      <button autoFocus onClick={() => closeScene()}>关闭查看器</button>
                    </div>
                    {viewerStatus ? <span className="viewer-status" role="status">{viewerStatus}</span> : null}
                  </dialog>
                )}
              </>
            )}
          </>
        )}
        </Transition>
        {message ? <Toast key={message} message={message} onDismiss={() => setMessage("")} /> : null}
        </div>
      </section>
      {quickOpen && <QuickActions projects={projects} onDismiss={dismissQuickActions} onSelect={selectQuickAction} />}
    </main>
  );
}

function UploadRow({ item, uploading, onCancel, onRetry }: {
  item: UploadItem;
  uploading: boolean;
  onCancel: () => void;
  onRetry: () => void;
}) {
  const fill = useRef<HTMLSpanElement>(null);
  const spring = useSpringValue(0);
  const target = Math.min(100, Math.max(0, item.progress)) / 100;
  useEffect(() => {
    if (motionEnabled()) spring.to(target, SPRING.settle);
    else spring.jump(target);
  }, [target]);
  useSpringBinding(spring.value, (value) => {
    if (fill.current) fill.current.style.transform = `scaleX(${Math.min(1, Math.max(0, value))})`;
  });
  return (
    <div className="upload-row">
      <p>
        {item.name} · {item.status} · {Math.round(item.progress)}%
        {item.status === "上传中" ? <button type="button" onClick={onCancel}>取消上传</button> : null}
        {item.retryable ? <button disabled={uploading} onClick={onRetry}>重试上传</button> : null}
      </p>
      <div className="upload-bar" role="progressbar" aria-label={`${item.name} 上传进度`}
        aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(item.progress)}>
        <span ref={fill} />
      </div>
    </div>
  );
}

function Toast({ message, onDismiss }: { message: string; onDismiss: () => void }) {
  const card = useRef<HTMLDivElement>(null);
  const dismissRef = useRef(onDismiss);
  dismissRef.current = onDismiss;
  const closing = useRef(false);
  const dismiss = useCallback((animated = true) => {
    if (closing.current) return;
    closing.current = true;
    const element = card.current;
    let settled = false;
    let timer = 0;
    const finish = () => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      dismissRef.current();
    };
    if (element && animated && motionEnabled()) {
      void animate(element, { opacity: [1, 0], y: [0, 8] }, { duration: 0.18, ease: [0.32, 0.72, 0, 1] })
        .then(finish);
      timer = window.setTimeout(finish, 500);
      return;
    }
    finish();
  }, []);
  const drag = useDragDismiss({
    axis: "x",
    dimension: 320,
    onProgress: (offset) => {
      if (card.current) card.current.style.transform = offset === 0 ? "" : `translateX(${offset}px)`;
    },
    onDismiss: () => dismiss(false),
  });
  useEffect(() => {
    const element = card.current;
    if (element && motionEnabled()) animate(element, { opacity: [0, 1], y: [16, 0] }, { type: "spring", ...toMotionSpring(SPRING.settle) });
    const timer = window.setTimeout(() => dismiss(), 8000);
    return () => window.clearTimeout(timer);
  }, [dismiss]);
  return (
    <div className="toast-wrap">
      <div ref={card} className="toast" role="status" {...drag}>
        {message}
        <button aria-label="关闭通知" onClick={() => dismiss()}>×</button>
      </div>
    </div>
  );
}

function metricText(value: unknown): string {
  const text = typeof value === "string" ? value : typeof value === "object" && value !== null ? JSON.stringify(value) : String(value);
  return text.length > 80 ? `${text.slice(0, 80)}…` : text;
}

function formatArtifactSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / 1024 ** 2).toFixed(1)} MiB`;
}

function PageControls({ label, page, next, busy, onChange }: {
  label: string; page: number; next: string | null; busy: boolean; onChange: (cursor?: string) => void;
}) {
  if (page === 1 && !next) return null;
  return <nav className="page-controls" aria-label={`${label}分页`}>
    <button type="button" disabled={busy || page === 1} onClick={() => onChange()}>上一页</button>
    <span aria-live="polite">第 {page} 页</span>
    <button type="button" disabled={busy || !next} onClick={() => { if (next) onChange(next); }}>下一页</button>
  </nav>;
}

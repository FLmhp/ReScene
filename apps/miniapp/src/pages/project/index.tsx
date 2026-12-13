import { Screen, WorkspaceEntry } from "../../screen";
import { AssetThumbnail } from "../../asset-thumbnail";
import { explainError, isOfflineError, ResceneApiError } from "@rescene/api-client";
import {
  ASSET_FILTERS, ASSET_PREFS_KEY, ASSET_SORTS, ASSET_STATUS_LABELS, ASSET_VIEWS,
  JOB_STATUS_LABELS, PROJECT_SECTIONS, RECONSTRUCTION_PROFILES,
  arrangeAssets, collectionSummary, defaultDirection, formatDateTime, parseAssetPrefs,
  reconcileWorkspaceSelection, selectWorkspaceAssets, selectionBytes,
} from "@rescene/schemas";
import type { Asset, AssetFilter, AssetView, Job, Profile, ProjectSection, ProjectWorkspace, WorkerStatus } from "@rescene/schemas";
import { isQueuedMediaMissing, MediaPreflightError, newIdempotencyKey, QUEUE_PAUSED, summarizeMediaWarnings, type QueueOwner } from "@rescene/uploader";
import { Button, Canvas, Input, Picker, Text, View } from "@tarojs/components";
import Taro, { useDidHide, useDidShow, useReady, useRouter, useUnload } from "@tarojs/taro";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { assertQueueOwner, client, currentQueueOwner, isQueueOwnerCurrent, onSessionExpired } from "../../api";
import { consumeMaterialsReturn } from "../../navigation";
import { useCollectionPrefs } from "../../collection-prefs";
import { IMAGE_EDIT_CANVAS_ID, type PreparedImageEdit } from "../../imageEdit";
import { discardQueued, enqueue, replayQueued, uploadQueued } from "../../queue";
import { ConfigureForm, type ConfigureState } from "../focus/configure";
import { ManagementFocus } from "../focus/management";
import { chooseMedia, inspectChosenFiles, persistChosenFile, removeManagedMedia, UploadError, UploadSelectionError, MINIAPP_FILE_COUNT, MINIAPP_FILE_LIMIT, type ChosenFile } from "../../upload";
import { ImageEditPanel } from "./ImageEditPanel";

type UploadItem = { owner: QueueOwner; id: string; file: ChosenFile; progress: number; status: "waiting" | "uploading" | "failed" | "done"; error?: string };
type ImageEditSession = { id: number; owner: QueueOwner; projectId: string; files: ChosenFile[] };
const UPLOAD_STATUS_LABELS: Record<UploadItem["status"], string> = { waiting: "等待上传", uploading: "上传中", failed: "上传失败", done: "已上传" };
type PageCandidate = { kind: "assets" | "jobs"; stack: string[]; projectId: string };
type Channel = { emit: (name: string, data: ConfigureState) => void };
const profiles: Profile[] = ["fast", "balanced", "quality"];
const ROLE_LABEL: Record<NonNullable<ProjectWorkspace["effective_role"]>, string> = {
  owner: "所有者",
  admin: "管理员",
  member: "成员",
  viewer: "只读",
};
type WorkspacePane = ProjectSection | "members" | "settings";
const WORKSPACE_PANES: readonly { value: WorkspacePane; label: string }[] = [
  ...PROJECT_SECTIONS,
  { value: "members", label: "成员" },
  { value: "settings", label: "设置" },
];
const message = (reason: unknown, fallback: string) => {
  if (reason instanceof ResceneApiError) {
    if (reason.status === 403) return "没有权限执行此操作，或你不是该项目成员。";
    if (reason.status === 404) return "项目或资源不存在，可能已被删除。";
    if (reason.status === 409) return reason.detail || "当前状态不允许此操作；请检查是否有进行中的任务。";
    return explainError(reason, reason.detail || fallback);
  }
  return reason instanceof Error ? reason.message : fallback;
};

function fileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 MiB";
  return `${(bytes / 1024 / 1024).toFixed(1)} MiB`;
}

function AssetItem({ asset, view, chosen, canWrite, onChoose, onRemove }: {
  asset: Asset;
  view: AssetView;
  chosen: boolean;
  canWrite: boolean;
  onChoose: () => void;
  onRemove: () => void;
}) {
  const selectable = canWrite && asset.status === "READY";
  const toggle = () => { if (selectable) onChoose(); };
  const checkbox = canWrite ? <Text className={`asset-tick${chosen ? " checked" : ""}`} aria-hidden>{chosen ? "✓" : ""}</Text> : null;
  if (view === "small" || view === "large") {
    return <View className={`asset-photo asset-photo-${view}${chosen ? " selected" : ""}`}>
      <View className="asset-photo-frame" role={canWrite ? "checkbox" : undefined}
        aria-checked={canWrite ? chosen : undefined} aria-disabled={!selectable} aria-label={asset.filename}
        onClick={toggle}>
        <AssetThumbnail asset={asset} />
        {checkbox}
        {asset.status === "FAILED" ? <Text className="asset-failed">上传失败</Text> : null}
      </View>
      {view === "large" ? <View className="asset-photo-caption" hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} onClick={toggle}>
        <Text className="asset-name">{asset.filename}</Text>
        <Text className="muted">{fileSize(asset.size)} · {ASSET_STATUS_LABELS[asset.status]}</Text>
      </View> : null}
      {canWrite ? <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact danger-action asset-delete" aria-label={`删除 ${asset.filename}`} onClick={onRemove}>删除</Button> : null}
    </View>;
  }
  return <View className={`asset-row-view${chosen ? " selected" : ""}`}>
    <View className="asset-row-main" role={canWrite ? "checkbox" : undefined}
      aria-checked={canWrite ? chosen : undefined} aria-disabled={!selectable} aria-label={asset.filename}
      onClick={toggle}>
      {checkbox ?? <Text className="asset-tick asset-tick-placeholder" aria-hidden />}
      <View className="asset-row-thumb"><AssetThumbnail asset={asset} /></View>
      <View className="asset-row-body">
        <Text className="asset-name">{asset.filename}</Text>
        <Text className="muted">{fileSize(asset.size)} · {ASSET_STATUS_LABELS[asset.status]}</Text>
        {view === "detail" ? <Text className="muted">状态：{ASSET_STATUS_LABELS[asset.status]} · 文件大小：{fileSize(asset.size)}</Text> : null}
      </View>
    </View>
    {asset.status === "FAILED" ? <Text className="status-chip status-failed">上传失败</Text> : null}
    {canWrite ? <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact danger-action" aria-label={`删除 ${asset.filename}`} onClick={onRemove}>删除</Button> : null}
  </View>;
}

export default function ProjectPage() {
  const params = useRouter()?.params ?? {};
  return <WorkspaceEntry hasTarget={Boolean(params.id)}><ProjectWorkspace params={params} /></WorkspaceEntry>;
}

function ProjectWorkspace({ params }: { params: Record<string, string | undefined> }) {
  const projectId = params.id ?? "";
  const [section, setSection] = useState<WorkspacePane>(() => WORKSPACE_PANES.find((pane) => pane.value === params.view)?.value ?? "materials");
  const requestedJob = useRef(params.job);
  const [assetPages, setAssetPages] = useState([""]);
  const [jobPages, setJobPages] = useState([""]);
  const assetPagesRef = useRef(assetPages);
  const jobPagesRef = useRef(jobPages);
  const candidate = useRef<PageCandidate | null>(null);
  const [pendingPage, setPendingPage] = useState<PageCandidate | null>(null);
  const [failedPage, setFailedPage] = useState<PageCandidate | null>(null);
  const requestId = useRef(0);
  const alive = useRef(true);
  const [detail, setDetail] = useState<ProjectWorkspace | null>(null);
  const [selected, setSelected] = useState<Asset[]>([]);
  const selectedIds = useMemo(() => new Set(selected.map((item) => item.id)), [selected]);
  const [assetPrefs, updateAssetPrefs] = useCollectionPrefs(ASSET_PREFS_KEY, parseAssetPrefs);
  const [assetQuery, setAssetQuery] = useState("");
  const [assetFilter, setAssetFilter] = useState<AssetFilter>("all");
  const [profile, setProfile] = useState<Profile>("balanced");
  const [worker, setWorker] = useState<WorkerStatus | null>(null);
  const [uploads, setUploads] = useState<UploadItem[]>([]);
  const [imageEdit, setImageEdit] = useState<ImageEditSession | null>(null);
  const [uploading, setUploading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [createdJob, setCreatedJob] = useState<string | null>(null);
  const [configureError, setConfigureError] = useState("");
  const [configureBlocked, setConfigureBlocked] = useState(false);
  const [inlineConfigure, setInlineConfigure] = useState(false);
  const [barHeight, setBarHeight] = useState<number | null>(null);
  const [visible, setVisible] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const createLock = useRef(false);
  const jobAttempt = useRef<{ signature: string; key: string } | null>(null);
  const selectLock = useRef(false);
  const uploadLock = useRef(false);
  const imageEditRef = useRef<ImageEditSession | null>(null);
  const pickingImages = useRef(false);
  const imageEditId = useRef(0);
  const channel = useRef<Channel | null>(null);
  const inlineConfigureRef = useRef(false);
  const projectRef = useRef(projectId);
  projectRef.current = projectId;
  const sectionRef = useRef(section);
  sectionRef.current = section;
  const visibleRef = useRef(visible);
  visibleRef.current = visible;
  const detailRef = useRef(detail);
  detailRef.current = detail;
  const role = detail?.effective_role;
  const canWrite = role === "owner" || role === "admin" || role === "member";
  const owner = currentQueueOwner();
  const configureState: ConfigureState = {
    chosenCount: selected.length, byteCount: selectionBytes(selected), profile,
    workerOnline: worker?.online ?? null, submitting: creating,
    canSubmit: Boolean(owner && canWrite && selected.length && !uploading && !creating && !createdJob && !configureBlocked),
    error: configureError, jobId: createdJob,
  };
  const stateRef = useRef(configureState);
  stateRef.current = configureState;
  const selectedRef = useRef(selected); selectedRef.current = selected;
  const canWriteRef = useRef(canWrite); canWriteRef.current = canWrite;
  const uploadingRef = useRef(uploading); uploadingRef.current = uploading;
  const createdRef = useRef(createdJob); createdRef.current = createdJob;

  function setImageEditSession(session: ImageEditSession | null): void {
    imageEditRef.current = session;
    setImageEdit(session);
  }
  function imageEditContextCurrent(session?: ImageEditSession): boolean {
    const current = imageEditRef.current;
    if (!current || (session && session.id !== current.id)) return false;
    return alive.current
      && visibleRef.current
      && sectionRef.current === "materials"
      && projectRef.current === projectId
      && current.projectId === projectId
      && canWriteRef.current
      && detailRef.current?.id === projectId
      && isQueueOwnerCurrent(current.owner);
  }
  function focusImageEditEntry(): void {
    Taro.nextTick(() => {
      try {
        void Taro.pageScrollTo({ selector: "#material-edit-entry", duration: 0 }).catch(() => undefined);
      } catch { /* page scroll is not available on every platform */ }
    });
  }
  function cancelImageEdit(reason: "user" | "warn" | "stale" | "hidden" | "navigation"): void {
    if (!imageEditRef.current) return;
    setImageEditSession(null);
    if (reason === "hidden" || reason === "navigation") return;
    if (reason === "stale") setError("项目、权限或登录状态已变化，图片编辑已取消。");
    else {
      setError("");
      setNotice("已取消图片编辑，未上传任何图片。");
    }
    if (sectionRef.current === "materials" && canWriteRef.current) focusImageEditEntry();
  }

  useEffect(() => { channel.current?.emit("configure-state", configureState); }, [selected, profile, worker, creating, canWrite, uploading, createdJob, configureError, configureBlocked]);
  useEffect(() => {
    alive.current = true;
    const session = imageEditRef.current;
    if (session && session.projectId !== projectId) {
      imageEditRef.current = null;
      setImageEdit(null);
    }
    return () => {
      alive.current = false;
      requestId.current += 1;
      candidate.current = null;
      channel.current = null;
      inlineConfigureRef.current = false;
    };
  }, [projectId]);

  function showSection(next: WorkspacePane) {
    if (next !== "materials") {
      sectionRef.current = next;
      cancelImageEdit("navigation");
    }
    setSection(next);
    void Taro.pageScrollTo({ scrollTop: 0, duration: 0 }).catch(() => undefined);
  }
  const measureBar = useCallback(() => {
    if (section !== "materials") { setBarHeight(null); return; }
    try {
      Taro.nextTick(() => {
        try {
          Taro.createSelectorQuery().select("#selection-bar").boundingClientRect().exec((results) => {
            const height = (results as { height?: number }[] | undefined)?.[0]?.height;
            setBarHeight(typeof height === "number" && height > 0 ? height : null);
          });
        } catch { setBarHeight(null); }
      });
    } catch { setBarHeight(null); }
  }, [section]);
  useReady(measureBar);
  useEffect(() => { measureBar(); }, [measureBar, selected.length]);
  const load = useCallback(async () => {
    if (!projectId) return;
    const request = ++requestId.current;
    const pending = candidate.current;
    const assetStack = pending?.kind === "assets" ? pending.stack : assetPagesRef.current;
    const jobStack = pending?.kind === "jobs" ? pending.stack : jobPagesRef.current;
    const requestOwner = currentQueueOwner();
    try {
      const value = await client.getWorkspace(projectId, assetStack[assetStack.length - 1], jobStack[jobStack.length - 1]);
      if (!alive.current || projectRef.current !== projectId || request !== requestId.current || candidate.current !== pending || (requestOwner && !isQueueOwnerCurrent(requestOwner))) return;
      setDetail(value);
      setSelected((current) => reconcileWorkspaceSelection(current, value.assets));
      if (pending) {
        if (pending.kind === "assets") { assetPagesRef.current = pending.stack; setAssetPages(pending.stack); }
        else { jobPagesRef.current = pending.stack; setJobPages(pending.stack); }
        candidate.current = null; setPendingPage(null); setFailedPage(null);
        void Taro.pageScrollTo({ selector: pending.kind === "assets" ? "#materials-list" : "#jobs-list", duration: 0 }).catch(() => undefined);
      }
      setError("");
      const target = requestedJob.current;
      if (target) {
        requestedJob.current = undefined;
        try {
          const targetJob = value.jobs.find((item) => item.id === target) ?? await client.getJob(target);
          if (!alive.current || projectRef.current !== projectId || request !== requestId.current || (requestOwner && !isQueueOwnerCurrent(requestOwner))) return;
          if (targetJob.project_id !== projectId) { setError("任务不属于此项目，请从任务列表选择。"); return; }
          setSection("tasks");
          await Taro.navigateTo({ url: focusUrl("job", targetJob.id) });
        } catch { if (alive.current) setError("无法打开指定任务，请从任务列表重试。"); }
      }
    } catch (reason) {
      if (!alive.current || projectRef.current !== projectId || request !== requestId.current || candidate.current !== pending || (requestOwner && !isQueueOwnerCurrent(requestOwner))) return;
      if (pending) { candidate.current = null; setPendingPage(null); setFailedPage(pending); }
      if (reason instanceof ResceneApiError && (reason.status === 401 || reason.status === 403 || reason.status === 404)) { setDetail(null); setSelected([]); setError(message(reason, "加载项目失败")); }
      else setError(pending ? '无法加载第 ' + pending.stack.length + ' 页' : message(reason, "加载项目失败"));
    }
  }, [projectId]);
  function focusUrl(view: string, jobId?: string) {
    return '/pages/focus/index?id=' + encodeURIComponent(projectId) + '&view=' + view + (jobId ? '&job=' + encodeURIComponent(jobId) : '');
  }
  async function openFocus(view: string, jobId?: string): Promise<boolean> {
    try { await Taro.navigateTo({ url: focusUrl(view, jobId) }); return true; }
    catch { void Taro.showToast({ title: "无法打开页面，请重试", icon: "none" }); return false; }
  }
  const loadWorker = useCallback(async () => {
    try { const value = await client.getWorkerStatus(); if (alive.current) setWorker(value); }
    catch { if (alive.current) setWorker(null); }
  }, []);
  useEffect(() => { if (visible) void load(); }, [load, visible]);
  useDidShow(() => {
    // The visible-state effect owns the single workspace load; replaying the
    // offline queue may add one more load only after it actually uploads.
    visibleRef.current = true;
    setVisible(true);
    channel.current = null;
    const current = currentQueueOwner();
    if (current && consumeMaterialsReturn(projectId, current.id)) { setSection("materials"); setError(""); }
    if (imageEditRef.current && !imageEditContextCurrent()) cancelImageEdit("stale");
    if (current) void replayQueued(current, () => undefined).then(({ uploaded }) => { if (uploaded && isQueueOwnerCurrent(current)) void load(); }).catch((reason) => { if (isQueueOwnerCurrent(current)) setError(message(reason, "同步离线上传失败")); });
  });
  useDidHide(() => {
    visibleRef.current = false;
    setVisible(false);
    // The system picker hides the page too; only a hide outside that picker
    // abandons the editor.
    if (!pickingImages.current) cancelImageEdit("hidden");
  });
  useUnload(() => {
    imageEditRef.current = null;
    pickingImages.current = false;
  });
  useEffect(() => {
    if (imageEditRef.current && !canWrite) {
      imageEditRef.current = null;
      setImageEdit(null);
      setError("你在此项目中只有查看权限，图片编辑已关闭。");
    }
  }, [canWrite]);
  useEffect(() => onSessionExpired(() => {
    setUploads([]); setSelected([]); setNotice(""); channel.current = null; inlineConfigureRef.current = false;
    imageEditRef.current = null;
    setImageEdit(null);
  }), []);

  async function runUploads(owner: QueueOwner, items: UploadItem[], indexes: number[]) {
    if (uploadLock.current || imageEditRef.current || !isQueueOwnerCurrent(owner)) return;
    uploadLock.current = true;
    setUploading(true);
    try {
      for (const index of indexes) {
        const item = items[index];
        if (!isQueueOwnerCurrent(owner)) return;
        if (item.owner.id !== owner.id || item.owner.generation !== owner.generation) continue;
        setUploads((current) => current.map((row, i) => i === index ? { ...row, status: "uploading", progress: 0, error: undefined } : row));
        try {
          await uploadQueued(owner, item.id, (progress) => setUploads((current) => current.map((row, i) => i === index ? { ...row, progress } : row)));
          if (!isQueueOwnerCurrent(owner)) return;
          setUploads((current) => current.map((row, i) => i === index ? { ...row, status: "done", progress: 100 } : row));
        } catch (reason) {
          if (!isQueueOwnerCurrent(owner)) return;
          const offline = isOfflineError(reason) || (reason instanceof UploadError && reason.offline);
          const missing = isQueuedMediaMissing(reason);
          setUploads((current) => current.map((row, i) => i === index ? {
            ...row,
            status: "failed",
            error: missing ? "本地素材副本已丢失，请移除后重新选择。" : offline ? "已保存，联网后自动重试。" : message(reason, "上传失败"),
          } : row));
        }
      }
      await load();
      if (isQueueOwnerCurrent(owner)) setUploads((current) => current.filter((item) => item.status !== "done"));
    } finally {
      uploadLock.current = false;
      setUploading(false);
    }
  }

  async function abandonUpload(item: UploadItem) {
    try {
      await discardQueued(item.owner, item.id);
      setUploads((current) => current.filter((row) => row.id !== item.id));
    } catch (reason) { setError(message(reason, "移除失败")); }
  }

  async function upload() {
    if (selectLock.current || uploadLock.current || imageEditRef.current) return;
    const owner = currentQueueOwner();
    if (!owner) { setError(QUEUE_PAUSED); return; }
    selectLock.current = true;
    setUploading(true);
    try {
      setError("");
      const files = await chooseMedia();
      const warnings = await inspectChosenFiles(files);
      assertQueueOwner(owner);
      if (warnings.length) {
        const result = await Taro.showModal({ title: "素材检查提示", content: summarizeMediaWarnings(warnings), confirmText: "仍然上传", cancelText: "重新选择" });
        if (!result.confirm) return;
      }
      const failed = uploads.filter((item) => item.status === "failed");
      const pending: UploadItem[] = [];
      for (const file of files) {
        const id = `upload-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
        let stored: { path: string; size: number };
        try {
          stored = persistChosenFile(owner, id, file);
        } catch (reason) {
          if (isQueueOwnerCurrent(owner)) setError(message(reason, `无法保存 ${file.name}，请检查设备存储后重新选择。`));
          continue;
        }
        try {
          await enqueue(owner, {
            kind: "upload",
            id,
            projectId,
            uri: stored.path,
            name: file.name,
            mimeType: file.contentType,
            size: stored.size,
            managed: true,
            createdAt: Date.now(),
          });
        } catch (reason) {
          removeManagedMedia(stored.path);
          throw reason;
        }
        pending.push({ owner, id, file: { ...file, path: stored.path, size: stored.size }, progress: 0, status: "waiting" });
      }
      const items = [...failed, ...pending];
      if (!isQueueOwnerCurrent(owner)) return;
      setUploads(items);
      await runUploads(owner, items, pending.map((_, index) => failed.length + index));
    } catch (reason) {
      if (!isQueueOwnerCurrent(owner) || (reason instanceof UploadSelectionError && reason.cancelled)) return;
      setError(reason instanceof MediaPreflightError ? reason.message : message(reason, "选择文件失败"));
    } finally {
      selectLock.current = false;
      setUploading(false);
    }
  }

  async function startImageEdit() {
    if (!canWrite || uploading || selectLock.current || uploadLock.current || imageEditRef.current) return;
    const owner = currentQueueOwner();
    if (!owner) { setError(QUEUE_PAUSED); return; }
    if (!detailRef.current || detailRef.current.id !== projectId) { setError("项目仍在加载，请稍后重试。"); return; }
    selectLock.current = true;
    pickingImages.current = true;
    setUploading(true);
    try {
      setError("");
      const files = await chooseMedia("images");
      if (!alive.current || projectRef.current !== projectId || sectionRef.current !== "materials"
        || !canWriteRef.current || detailRef.current?.id !== projectId || !isQueueOwnerCurrent(owner)) {
        if (alive.current && visibleRef.current) setError("项目、权限或登录状态已变化，请重新选择图片。");
        return;
      }
      if (!files.length) return;
      setImageEditSession({ id: ++imageEditId.current, owner, projectId, files });
      setNotice("");
    } catch (reason) {
      if (reason instanceof UploadSelectionError && reason.cancelled) return;
      if (alive.current) setError(reason instanceof UploadSelectionError || reason instanceof MediaPreflightError
        ? reason.message
        : message(reason, "选择图片失败"));
    } finally {
      pickingImages.current = false;
      selectLock.current = false;
      if (alive.current) setUploading(false);
    }
  }

  async function handoffImageEdit(results: readonly PreparedImageEdit[], isCurrent: () => boolean): Promise<void> {
    const session = imageEditRef.current;
    if (!session) throw new Error("图片编辑已结束，请重新选择。");
    if (!imageEditContextCurrent(session) || !isCurrent()) { cancelImageEdit("stale"); return; }
    if (selectLock.current || uploadLock.current) throw new Error("已有选择或上传正在进行，请稍后再试。");
    selectLock.current = true;
    const owner = session.owner;
    const stored: { id: string; path: string }[] = [];
    const queued: string[] = [];
    const discardStored = async (): Promise<void> => {
      // A failed batch must not leave half a queue behind. `discardQueued`
      // owns the managed copy of an entry that was already written.
      for (const id of queued) {
        try { await discardQueued(owner, id); } catch { /* queue storage may be the failure */ }
      }
      for (const item of stored) removeManagedMedia(item.path);
    };
    const stale = async (): Promise<boolean> => {
      if (imageEditContextCurrent(session) && isCurrent()) return false;
      await discardStored();
      cancelImageEdit("stale");
      return true;
    };

    try {
      if (!results.length) throw new Error("没有可上传的图片，请重新生成预览。");
      for (const result of results) {
        if (!result.file.size) throw new Error(`${result.plan.name} 是空文件，请重新生成预览。`);
        if (result.file.contentType !== result.plan.mimeType) {
          throw new Error(`${result.plan.name} 的输出格式不一致，请重新生成预览。`);
        }
        if (result.file.size > MINIAPP_FILE_LIMIT) {
          throw new Error(`${result.plan.name} 超过单文件 ${MINIAPP_FILE_LIMIT / 1024 / 1024} MiB 的限制，请选择较短的最长边或 JPG。`);
        }
      }
      const warnings = await inspectChosenFiles(results.map((result) => result.file));
      assertQueueOwner(owner);
      if (await stale()) return;
      if (warnings.length) {
        const choice = await Taro.showModal({
          title: "素材检查提示",
          content: summarizeMediaWarnings(warnings),
          confirmText: "仍然上传",
          cancelText: "重新选择",
        });
        if (await stale()) return;
        if (!choice.confirm) {
          // The warning's "重新选择" abandons the whole edited batch: no queue
          // entry, no managed copy, and no request to the upload session.
          cancelImageEdit("warn");
          return;
        }
      }

      const pending: UploadItem[] = [];
      for (const result of results) {
        if (await stale()) return;
        const id = `upload-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
        let persisted: { path: string; size: number };
        try {
          persisted = persistChosenFile(owner, id, result.file);
        } catch (reason) {
          throw new Error(`${result.plan.name}：${message(reason, "无法保存到本地上传队列，请检查设备存储。")}`);
        }
        stored.push({ id, path: persisted.path });
        pending.push({
          owner,
          id,
          file: { ...result.file, path: persisted.path, size: persisted.size },
          progress: 0,
          status: "waiting",
        });
      }
      assertQueueOwner(owner);
      if (await stale()) return;

      for (const item of pending) {
        if (await stale()) return;
        await enqueue(owner, {
          kind: "upload",
          id: item.id,
          projectId: session.projectId,
          uri: item.file.path,
          name: item.file.name,
          mimeType: item.file.contentType,
          size: item.file.size,
          managed: true,
          createdAt: Date.now(),
        });
        queued.push(item.id);
      }
      if (await stale()) return;

      const existing = uploads.filter((item) => item.status !== "done");
      const items = [...existing, ...pending];
      setUploads(items);
      setError("");
      setImageEditSession(null);
      setNotice(`已将 ${pending.length} 张处理后的图片加入上传队列。`);
      void runUploads(owner, items, pending.map((_, index) => existing.length + index));
    } catch (reason) {
      await discardStored();
      if (!imageEditContextCurrent(session) || !isCurrent()) {
        cancelImageEdit("stale");
        return;
      }
      throw reason instanceof Error ? reason : new Error(message(reason, "无法加入上传队列"));
    } finally {
      selectLock.current = false;
    }
  }


  async function createJob(chosenProfile: Profile) {
    const currentOwner = currentQueueOwner();
    const assets = selectedRef.current;
    if (createLock.current || createdRef.current) return;
    if (!profiles.includes(chosenProfile) || !currentOwner || !canWriteRef.current || !assets.length || uploadingRef.current) {
      setConfigureError("选材、权限或上传状态已变化，请返回素材检查后重试。"); return;
    }
    createLock.current = true;
    setProfile(chosenProfile); setConfigureError(""); setConfigureBlocked(false); setCreating(true);
    const ids = assets.map((asset) => asset.id);
    const signature = JSON.stringify([chosenProfile, [...ids].sort()]);
    const attempt = jobAttempt.current?.signature === signature ? jobAttempt.current : { signature, key: newIdempotencyKey() };
    jobAttempt.current = attempt;
    try {
      const result = await client.createJob(projectId, chosenProfile, ids, attempt.key);
      if (!alive.current || projectRef.current !== projectId || !isQueueOwnerCurrent(currentOwner)) return;
      jobAttempt.current = null;
      createdRef.current = result.id; setCreatedJob(result.id); setSection("tasks");
      setNotice("任务已创建");
      if (inlineConfigureRef.current) {
        const opened = await openFocus("job", result.id);
        if (opened) { inlineConfigureRef.current = false; setInlineConfigure(false); }
      }
      void load();
    } catch (reason) {
      if (alive.current && projectRef.current === projectId && isQueueOwnerCurrent(currentOwner)) {
        setConfigureError(message(reason, "创建任务失败"));
        if (reason instanceof ResceneApiError && (reason.status === 403 || reason.status === 404 || reason.status === 422)) setConfigureBlocked(true);
      }
    } finally {
      createLock.current = false;
      if (alive.current && projectRef.current === projectId && isQueueOwnerCurrent(currentOwner)) setCreating(false);
    }
  }
  const createRef = useRef(createJob); createRef.current = createJob;
  function pickProfile(value: Profile) { if (profiles.includes(value)) setProfile(value); }
  async function openConfigure() {
    if (!canWrite || !selected.length || uploading || creating || imageEditRef.current) return;
    channel.current = null;
    setCreatedJob(null); createdRef.current = null; setConfigureError(""); setConfigureBlocked(false); setNotice("");
    void loadWorker();
    let supported = false;
    try { supported = Taro.canIUse("EventChannel"); } catch { supported = false; }
    if (!supported) { inlineConfigureRef.current = true; setInlineConfigure(true); return; }
    try {
      await Taro.navigateTo({
        url: focusUrl("configure"),
        events: {
          "configure-ready": () => channel.current?.emit("configure-state", stateRef.current),
          "configure-pick": (data: { profile: Profile }) => pickProfile(data?.profile),
          "configure-submit": (data: { profile: Profile }) => { void createRef.current(data?.profile); },
          "configure-close": () => { channel.current = null; },
        },
        success: (result) => {
          if (result.eventChannel && typeof result.eventChannel.emit === "function") {
            channel.current = result.eventChannel;
            channel.current.emit("configure-state", stateRef.current);
          } else {
            void Taro.navigateBack().then(() => { inlineConfigureRef.current = true; setInlineConfigure(true); }).catch(() => { void Taro.showToast({ title: "无法打开页面，请重试", icon: "none" }); });
          }
        },
      });
    } catch { channel.current = null; void Taro.showToast({ title: "无法打开页面，请重试", icon: "none" }); }
  }
  function choose(assets: Asset[], imagesOnly = false) {
    try { setSelected(selectWorkspaceAssets(selected, assets, imagesOnly)); setError(""); }
    catch (reason) { void Taro.showModal({ title: "无法选择素材", content: message(reason, "请检查已选素材"), showCancel: false }); }
  }
  function movePage(next: PageCandidate) {
    if (candidate.current || next.projectId !== projectId) return;
    candidate.current = next; setPendingPage(next); setFailedPage(null); setError("");
    void load();
  }
  function pageControls(kind: "assets" | "jobs", next: string | null) {
    const pages = kind === "assets" ? assetPages : jobPages;
    if (pages.length === 1 && !next && !pendingPage && !failedPage) return null;
    return <View className="page-controls">
      <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact" disabled={Boolean(pendingPage) || pages.length === 1} onClick={() => movePage({ kind, stack: pages.slice(0, -1), projectId })}>上一页</Button>
      <Text className="muted">第 {pages.length} 页</Text>
      <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact" disabled={Boolean(pendingPage) || !next || pages.includes(next)} onClick={() => { if (next && !pages.includes(next)) movePage({ kind, stack: [...pages, next], projectId }); }}>下一页</Button>
      {pendingPage?.kind === kind ? <Text className="muted">正在加载第 {pendingPage.stack.length} 页…</Text> : null}
    </View>;
  }
  async function removeAsset(asset: Asset) {
    const result = await Taro.showModal({ title: "删除素材", content: '确定删除「' + asset.filename + '」？' });
    if (!result.confirm) return;
    try { await client.deleteAsset(asset.id); setSelected((current) => current.filter((item) => item.id !== asset.id)); await load(); }
    catch (reason) { setError(message(reason, "删除失败，请稍后重试。")); }
  }
  if (inlineConfigure) {
    const back = () => { inlineConfigureRef.current = false; setInlineConfigure(false); };
    return <Screen>
      {configureState.chosenCount ? <ConfigureForm state={configureState} onPick={pickProfile} onSubmit={(value) => void createJob(value)} onBack={back} onOpenJob={() => { if (createdJob) void openFocus("job", createdJob).then((opened) => { if (opened) back(); }); }} />
        : <><Text className="error">无法恢复选材，请返回素材重新选择。</Text><Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" onClick={back}>返回素材</Button></>}
    </Screen>;
  }
  const jobs = detail?.jobs ?? [];
  const displayedJobs = section === "results" ? jobs.filter((item) => item.status === "SUCCEEDED" && item.reconstruction_id) : jobs;
  const assetSortLabel = ASSET_SORTS.find(item => item.id === assetPrefs.sort)?.label ?? "";
  const assetFilterLabel = ASSET_FILTERS.find(item => item.id === assetFilter)?.label ?? "";
  const arrangedAssets = arrangeAssets(detail?.assets ?? [], {
    query: assetQuery, filter: assetFilter, sort: assetPrefs.sort, direction: assetPrefs.direction, selected: selectedIds,
  });
  const activeImageEdit = imageEdit && imageEdit.projectId === projectId ? imageEdit : null;
  return <Screen>
    <Canvas type="2d" id={IMAGE_EDIT_CANVAS_ID} className="image-edit-canvas" />
    <View className="page-head">
      <View className="page-head-copy">
        <Text className="title">{detail?.name ?? "项目"}</Text>
        {detail ? <View className="page-head-meta">
          <Text className="status-chip">{ROLE_LABEL[detail.effective_role]}</Text>
          <Text className="muted">{detail.asset_count} 个素材 · {detail.job_count} 个任务</Text>
        </View> : null}
      </View>
    </View>
    {detail ? <View className="workspace-tabs">
      <View className="segmented" style={`--index:${Math.max(0, WORKSPACE_PANES.findIndex(({ value }) => value === section))};--tab-count:${WORKSPACE_PANES.length}`}>
        <View className="segmented-indicator" aria-hidden />
        {WORKSPACE_PANES.map(({ value, label }) => {
        const count = value === "materials" ? detail.asset_count : value === "tasks" ? detail.job_count : value === "results" ? jobs.filter((item) => item.status === "SUCCEEDED" && item.reconstruction_id).length : null;
        return <Button key={value} className={'button tab' + (section === value ? ' active' : '')} aria-pressed={section === value} onClick={() => showSection(value)}>{label}{count !== null ? <Text className="pane-count">{count}</Text> : null}</Button>;
      })}</View>
    </View> : null}
    {!projectId ? <Text className="error">缺少项目参数，请返回项目列表重新打开。</Text> : null}
    {projectId && !detail && !error ? <View className="skeleton-stack" aria-live="polite">
      <Text className="muted">正在加载项目…</Text>
      <View className="skeleton-line" />
      <View className="skeleton-line short" />
    </View> : null}
    {error ? <View className="empty-state" role="status">
      <Text className="error">{error}</Text>
      <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" onClick={() => failedPage ? movePage(failedPage) : void load()}>{failedPage ? "重试翻页" : "重试加载"}</Button>
    </View> : null}
    {notice ? <View className="page-head-meta" aria-live="polite"><Text>{notice}</Text>{createdJob ? <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact" onClick={() => void openFocus("job", createdJob)}>查看任务</Button> : null}</View> : null}
    {configureError && !inlineConfigure ? <View className="card"><Text className="error">{configureError}</Text><Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" onClick={() => void openConfigure()}>重新配置</Button></View> : null}
    {detail && !canWrite ? <Text className="muted">你在此项目中只有查看权限，无法选择素材或创建任务。</Text> : null}
    {detail && (section === "members" || section === "settings") ? <ManagementFocus projectId={projectId} pane={section} /> : null}
    {detail && section === "materials" ? <View id="materials-list">
      <View className="project-heading"><Text className="section-heading">素材</Text></View>
      {canWrite ? <>
        <View className="material-actions">
          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button" disabled={uploading || Boolean(activeImageEdit)} onClick={upload}>选择图片或视频</Button>
          <Button id="material-edit-entry" hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" disabled={uploading || Boolean(activeImageEdit)} onClick={() => void startImageEdit()}>编辑后上传图片</Button>
        </View>
        <Text className="muted">每次最多 {MINIAPP_FILE_COUNT} 个，单文件 ≤ {MINIAPP_FILE_LIMIT / 1024 / 1024} MiB。同一任务可选一组 JPG / PNG 或一个视频。</Text>
      </> : null}
      {canWrite && activeImageEdit ? <ImageEditPanel key={activeImageEdit.id}
        files={activeImageEdit.files}
        isContextCurrent={imageEditContextCurrent}
        onCancel={() => cancelImageEdit("user")}
        onStale={() => cancelImageEdit("stale")}
        onHandoff={handoffImageEdit} /> : null}
      {uploads.map((item, index) => {
        const percent = Math.max(0, Math.min(100, Math.round(item.progress)));
        const failed = item.status === "failed";
        return <View className="row upload-row" key={item.id}>
          <Text>{item.file.name} · {UPLOAD_STATUS_LABELS[item.status]} · {percent}%</Text>
          {failed && item.error ? <Text className="muted">{item.error}</Text> : null}
          <View className="upload-bar" role="progressbar" aria-label={`${item.file.name} 上传进度`}
            aria-valuemin="0" aria-valuemax="100" aria-valuenow={percent}>
            <View className="upload-bar-fill" style={{ transform: `scaleX(${percent / 100})` }} />
          </View>
          {failed ? <View className="upload-row-actions">
            <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" disabled={uploading || Boolean(activeImageEdit)} onClick={() => void runUploads(item.owner, uploads, [index])}>重试上传</Button>
            <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" disabled={uploading || Boolean(activeImageEdit)} onClick={() => void abandonUpload(item)}>移除此项</Button>
          </View> : null}
        </View>;
      })}
      <View className="collection-toolbar">
        <View className="field">
          <Text className="label">搜索文件名</Text>
          <Input className="input" value={assetQuery} placeholder="搜索文件名"
            onInput={(event) => setAssetQuery(event.detail.value)} />
        </View>
        <View className="collection-selects">
          <Picker mode="selector" range={ASSET_FILTERS.map(item => item.label)}
            value={Math.max(0, ASSET_FILTERS.findIndex(item => item.id === assetFilter))}
            onChange={(event) => {
              const option = ASSET_FILTERS[Number(event.detail.value)];
              if (option) setAssetFilter(option.id);
            }}>
            <View className="collection-select" aria-label={`筛选：${assetFilterLabel}`}>筛选：{assetFilterLabel} ▾</View>
          </Picker>
          <Picker mode="selector" range={ASSET_SORTS.map(item => item.label)}
            value={Math.max(0, ASSET_SORTS.findIndex(item => item.id === assetPrefs.sort))}
            onChange={(event) => {
              const option = ASSET_SORTS[Number(event.detail.value)];
              if (option) updateAssetPrefs({ sort: option.id, direction: defaultDirection(ASSET_SORTS, option.id) });
            }}>
            <View className="collection-select" aria-label={`排序：${assetSortLabel}`}>排序：{assetSortLabel} ▾</View>
          </Picker>
        </View>
        <View className="collection-actions">
          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact collection-direction"
            aria-label={`当前按${assetSortLabel}${assetPrefs.direction === "asc" ? "升序" : "降序"}，点击切换`}
            onClick={() => updateAssetPrefs({ direction: assetPrefs.direction === "asc" ? "desc" : "asc" })}>
            {assetPrefs.direction === "asc" ? "升序 ↑" : "降序 ↓"}
          </Button>
          <View className="collection-views" role="group" aria-label="显示方式">
            {ASSET_VIEWS.map(view => <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} key={view.id}
              className={`button ghost compact${assetPrefs.view === view.id ? " selected" : ""}`}
              aria-pressed={assetPrefs.view === view.id}
              onClick={() => updateAssetPrefs({ view: view.id })}>{view.label}</Button>)}
          </View>
        </View>
      </View>
      {!detail.assets.length && !uploads.length ? <Text className="muted">暂无素材</Text> : null}
      {detail.assets.length > 0 && !arrangedAssets.length ? <View className="collection-empty">
        <Text className="muted">没有符合条件的内容。</Text>
        <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact" onClick={() => { setAssetQuery(""); setAssetFilter("all"); }}>清除筛选</Button>
      </View> : null}
      {canWrite && detail.assets.some((asset) => asset.status === "READY") ? <View className="selection-tools"><Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact" onClick={() => choose(detail.assets, true)}>全选本页图片</Button><Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact" disabled={!selected.length} onClick={() => setSelected([])}>清空选择</Button></View> : canWrite && detail.assets.length ? <Text className="muted">本页没有可选择的素材。</Text> : null}
      <View className={assetPrefs.view === "small" ? "asset-photos small" : assetPrefs.view === "large" ? "asset-photos large" : "asset-rows"}>
        {arrangedAssets.map((asset) => <AssetItem key={asset.id} asset={asset} view={assetPrefs.view}
          chosen={selectedIds.has(asset.id)} canWrite={canWrite}
          onChoose={() => choose([asset])} onRemove={() => void removeAsset(asset)} />)}
      </View>
      <Text className="collection-foot" aria-live="polite">
        {collectionSummary(arrangedAssets.length, detail.assets.length, "张素材", assetSortLabel, assetPrefs.direction)}
      </Text>
      {pageControls("assets", detail.nextAssetCursor)}
    </View> : null}
    {detail && (section === "tasks" || section === "results") ? <View id="jobs-list">
      <Text className="section-heading">{section === "tasks" ? "任务" : "结果"}</Text>
      {section === "results" ? <Text className="muted">结果按任务页显示。</Text> : null}
      {displayedJobs.map((item: Job) => <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button route-option" key={item.id} onClick={() => void openFocus(section === "tasks" ? "job" : "result", item.id)}>
        <View className="job-head"><Text className="label">{RECONSTRUCTION_PROFILES[item.profile].title}</Text><Text className={`status-chip status-${item.status.toLowerCase()}`}>{JOB_STATUS_LABELS[item.status]}</Text></View>
        <Text className="muted">{formatDateTime(item.created_at)} · {item.id.slice(0, 8)}</Text>
      </Button>)}
      {!displayedJobs.length ? <View className="empty-state">
        <Text>{section === "results" ? "本页暂无重建结果" : "本页暂无任务"}</Text>
        {section === "results" ? <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" onClick={() => showSection("tasks")}>查看任务</Button> : null}
      </View> : null}
      {pageControls("jobs", detail.nextJobCursor)}
    </View> : null}
    {canWrite && detail && section === "materials" ? <>
      {barHeight !== null ? <View className="selection-spacer" style={{ height: barHeight + "px" }} /> : null}
      <View id="selection-bar" className={'selection-bar' + (barHeight === null ? ' inline' : '')}><Text className="label">已选 {selected.length} 个</Text><Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button" disabled={!selected.length || uploading || Boolean(activeImageEdit)} onClick={() => void openConfigure()}>配置重建</Button></View>
    </> : null}
  </Screen>;
}

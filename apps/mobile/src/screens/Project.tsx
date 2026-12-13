import { explainError, isOfflineError, ResceneApiError } from "@rescene/api-client";
import {
  ASSET_FILTERS, ASSET_SORTS, ASSET_STATUS_LABELS, ASSET_VIEWS, JOB_STATUS_LABELS, PROJECT_SECTIONS, RECONSTRUCTION_PROFILES,
  arrangeAssets, defaultDirection, formatDateTime, reconcileWorkspaceSelection, selectWorkspaceAssets, selectionBytes,
} from "@rescene/schemas";
import type { Asset, AssetFilter, MemberRole, Profile, ProjectSection, ProjectWorkspace, ProjectMember } from "@rescene/schemas";
import * as DocumentPicker from "expo-document-picker";
import { useCallback, useEffect, useRef, useState, type ComponentRef } from "react";
import { AccessibilityInfo, Alert, AppState, findNodeHandle, Pressable, ScrollView, StyleSheet, Text as NativeText, View } from "react-native";
import Animated, { useAnimatedStyle, useSharedValue } from "react-native-reanimated";

import { assertQueueOwner, client, currentQueueOwner, isQueueOwnerCurrent, onSessionExpired } from "../api";
import { AssetThumbnail } from "../AssetThumbnail";
import { CollectionEmpty, CollectionFooter, CollectionToolbar, formatSize, useAssetPrefs } from "../collection";
import { discardQueued, enqueue, replayQueued, uploadQueued } from "../queue";
import { useAppearance } from "../appearance";
import { ImageEditPanel } from "../ImageEditPanel";
import { removePickedCacheUris, type PreparedImageEdit } from "../imageEdit";
import { GRID_GAP, useLayout } from "../layout";
import { radii, spacing } from "../theme";
import type { Palette } from "@rescene/design-tokens";
import { IMAGE_EDIT_BAD_FORMAT, imageEditMime, isQueuedMediaMissing, MediaPreflightError, mediaType, newIdempotencyKey, QUEUE_PAUSED, summarizeMediaWarnings, uploadErrorCode, type QueueOwner } from "@rescene/uploader";
import { inspectPickedFiles, isOutOfSpaceError, isStorageShortage, persistPickedFile, removeManagedMedia, type PickedFile } from "../upload";
import { Button, Card, Chip, ErrorText, Field, ScaledText as Text, Screen, StatusChip, useConfirm, useTextStyles } from "../ui";
import { springTo, useReducedMotion } from "../motion";

const PROFILES: Profile[] = ["fast", "balanced", "quality"];
const ROLE_LABEL = { owner: "所有者", admin: "管理员", member: "成员", viewer: "只读" };
const FORM_WIDTH = { maxWidth: 560, width: "100%" as const, alignSelf: "center" as const };
type Upload = { owner: QueueOwner; id: string; file: PickedFile; progress: number; status: "uploading" | "failed" | "done"; error?: string };
type PageRequest = { kind: "assets" | "jobs"; stack: string[]; projectId: string };
type ImageEditSession = { id: number; projectId: string; owner: QueueOwner; files: PickedFile[] };
type HandoffFlight = {
  session: number;
  batch: readonly PreparedImageEdit[];
  entries: Map<PreparedImageEdit, string>;
  confirmed: boolean;
};

export type ProjectDraft = { assets: Asset[]; profile: Profile; section: ProjectSection; assetPages: string[]; jobPages: string[] };

export function ProjectScreen({ project, draft, page, managementSection, backLabel = "返回项目列表", onJob, onBack, onConfigure, onManagement, onNavigateRoot, materialsRequest }: {
  project: { id: string; name: string };
  draft?: ProjectDraft;
  page: "project" | "configure" | "project-management" | null;
  /** Which management card the project tabs opened; undefined shows both. */
  managementSection?: "members" | "settings";
  backLabel?: string;
  onJob: (jobId: string, draft: ProjectDraft, entry: "job" | "result") => void;
  onBack: () => void;
  onConfigure: () => void;
  onManagement: (section?: "members" | "settings") => void;
  onNavigateRoot: (page: "projects" | "notifications" | "settings") => void;
  materialsRequest?: number;
}) {
  const { theme, scale } = useAppearance();
  const confirm = useConfirm();
  const textStyles = useTextStyles();
  const layout = useLayout();
  const styles = stylesFor(theme);
  const materialHeading = useRef<ComponentRef<typeof NativeText>>(null);
  const [section, setSection] = useState<ProjectSection>(draft?.section ?? "materials");
  useEffect(() => { if (materialsRequest) setSection("materials"); }, [materialsRequest]);
  const [assetPages, setAssetPages] = useState(draft?.assetPages ?? [""]);
  const [jobPages, setJobPages] = useState(draft?.jobPages ?? [""]);
  const committedPages = useRef({ assets: draft?.assetPages ?? [""], jobs: draft?.jobPages ?? [""] });
  const pendingPage = useRef<PageRequest | null>(null);
  const [loadingPage, setLoadingPage] = useState<PageRequest | null>(null);
  const [failedPage, setFailedPage] = useState<PageRequest | null>(null);
  const [scrollReset, setScrollReset] = useState(0);
  useEffect(() => { setScrollReset((value) => value + 1); }, [section]);
  const requestId = useRef(0);
  const membersRequest = useRef(0);
  const [membersError, setMembersError] = useState("");
  const [workerOnline, setWorkerOnline] = useState<boolean | null>(null);
  const [detail, setDetail] = useState<ProjectWorkspace | null>(null);
  const [members, setMembers] = useState<ProjectMember[]>([]);
  const [selected, setSelected] = useState<Asset[]>(draft?.assets ?? []);
  const [assetQuery, setAssetQuery] = useState("");
  const [assetFilter, setAssetFilter] = useState<AssetFilter>("all");
  const [refreshing, setRefreshing] = useState(false);
  const { prefs: assetPrefs, update: updateAssetPrefs, saveError: assetPrefsError } = useAssetPrefs();
  const [profile, setProfile] = useState<Profile>(draft?.profile ?? "balanced");
  const [uploads, setUploads] = useState<Upload[]>([]);
  const [imageEdit, setImageEdit] = useState<ImageEditSession | null>(null);
  const [editPicking, setEditPicking] = useState(false);
  const imageEditSequence = useRef(0);
  const imageEditRef = useRef<ImageEditSession | null>(null);
  imageEditRef.current = imageEdit;
  const handoffState = useRef<HandoffFlight | null>(null);
  const handoffFlight = useRef(false);
  const mounted = useRef(true);
  const sectionRef = useRef(section);
  sectionRef.current = section;
  const canWriteRef = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => onSessionExpired(() => {
    imageEditRef.current = null;
    setImageEdit(null);
  }), []);
  const [name, setName] = useState(project.name);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<MemberRole>("member");
  const [busy, setBusy] = useState(false);
  const [creating, setCreating] = useState(false);
  const mutationFlight = useRef(false);
  const jobFlight = useRef(false);
  const jobAttempt = useRef<{ signature: string; key: string } | null>(null);
  const uploadSequence = useRef(0);
  const picking = useRef(false);
  const uploadLock = useRef(false);
  const [checkingMedia, setCheckingMedia] = useState(false);
  const [uploading, setUploading] = useState(false);
  const replayed = useRef(false);
  const [inviteNotice, setInviteNotice] = useState("");
  const [issuedInvitation, setIssuedInvitation] = useState<{ email: string; code: string } | null>(null);
  const invitationContext = useRef(0);
  const [error, setError] = useState("");
  const [errorPage, setErrorPage] = useState<typeof page>(page);
  const pageRef = useRef(page);
  pageRef.current = page;
  const detailRef = useRef(detail);
  detailRef.current = detail;
  const clearError = useCallback(() => { setError(""); setErrorPage(null); }, []);
  const fail = useCallback((text: string, scope: typeof page = pageRef.current) => { setError(text); setErrorPage(scope); }, []);

  useEffect(() => {
    setIssuedInvitation(null);
    return () => { invitationContext.current += 1; };
  }, [project.id, page]);
  useEffect(() => {
    if (!issuedInvitation) return;
    const timer = setTimeout(() => setIssuedInvitation(null), 120_000);
    const subscription = AppState.addEventListener("change", (state) => {
      if (state !== "active") setIssuedInvitation(null);
    });
    return () => { clearTimeout(timer); subscription.remove(); };
  }, [issuedInvitation]);

  const load = useCallback(async () => {
    const request = ++requestId.current;
    const candidate = pendingPage.current;
    const scope = candidate ? "project" : pageRef.current;
    const assets = candidate?.kind === "assets" ? candidate.stack : committedPages.current.assets;
    const jobs = candidate?.kind === "jobs" ? candidate.stack : committedPages.current.jobs;
    try {
      const next = await client.getWorkspace(project.id, assets[assets.length - 1], jobs[jobs.length - 1]);
      if (request !== requestId.current || candidate !== pendingPage.current) return;
      setDetail(next);
      setName(next.name);
      setSelected((current) => reconcileWorkspaceSelection(current, next.assets));
      clearError();
      if (candidate) {
        committedPages.current = { assets, jobs };
        setAssetPages(assets);
        setJobPages(jobs);
        pendingPage.current = null;
        setLoadingPage(null);
        setFailedPage(null);
        setScrollReset((value) => value + 1);
        AccessibilityInfo.announceForAccessibility(`${candidate.kind === "assets" ? "素材" : "任务"}列表第 ${candidate.stack.length} 页已加载`);
      }
    } catch (reason) {
      if (request !== requestId.current || candidate !== pendingPage.current) return;
      if (reason instanceof ResceneApiError && [401, 403, 404].includes(reason.status)) setDetail(null);
      if (candidate) {
        pendingPage.current = null;
        setLoadingPage(null);
        setFailedPage(candidate);
        fail(`无法加载第 ${candidate.stack.length} 页：${explainError(reason, "请重试")}`, scope);
      } else fail(explainError(reason, "加载失败"), scope);
    }
  }, [clearError, fail, project.id]);
  useEffect(() => { void load(); return () => { requestId.current += 1; pendingPage.current = null; }; }, [load]);
  const previousPage = useRef(page);
  useEffect(() => {
    const returned = previousPage.current !== page && page === "project";
    previousPage.current = page;
    if (returned) void load();
  }, [load, page]);
  const loadMembers = useCallback(async () => {
    const request = ++membersRequest.current;
    setMembersError("");
    try {
      const next = await client.listMembers(project.id);
      if (request === membersRequest.current) setMembers(next);
    } catch (reason) {
      if (request === membersRequest.current) setMembersError(explainError(reason, "加载成员失败"));
    }
  }, [project.id]);
  useEffect(() => {
    if (page !== "project-management") return;
    void loadMembers();
    return () => { membersRequest.current += 1; };
  }, [loadMembers, page]);
  useEffect(() => {
    if (page !== "configure") return;
    if (detailRef.current) void load();
    let active = true;
    let polling = false;
    async function refreshWorker() {
      if (!active || polling) return;
      polling = true;
      try {
        const status = await client.getWorkerStatus().catch(() => null);
        if (active) setWorkerOnline(status?.online ?? null);
      } finally {
        polling = false;
      }
    }
    void refreshWorker();
    const timer = setInterval(() => {
      if (AppState.currentState === "active") void refreshWorker();
    }, 15_000);
    const subscription = AppState.addEventListener("change", (state) => {
      if (state === "active") void refreshWorker();
    });
    return () => { active = false; clearInterval(timer); subscription.remove(); };
  }, [load, page]);

  useEffect(() => {
    if (replayed.current) return;
    replayed.current = true;
    const owner = currentQueueOwner();
    if (!owner) return;
    void replayQueued(owner, () => undefined).then(({ uploaded }) => {
      if (isQueueOwnerCurrent(owner) && uploaded) void load();
    }).catch(() => undefined);
  }, [load]);

  const canManage = detail?.effective_role === "owner" || detail?.effective_role === "admin";
  const canWrite = canManage || detail?.effective_role === "member";
  canWriteRef.current = canWrite;
  useEffect(() => {
    if (!imageEdit) return;
    if (imageEdit.projectId !== project.id || page !== "project" || section !== "materials" ||
      !canWrite || !isQueueOwnerCurrent(imageEdit.owner)) {
      imageEditRef.current = null;
      setImageEdit(null);
    }
  }, [canWrite, imageEdit, page, project.id, section]);
  useEffect(() => {
    if (!imageEdit) handoffState.current = null;
  }, [imageEdit]);
  const errorVisible = Boolean(error) && !failedPage && (errorPage === page || !detail);

  async function mutate(action: () => Promise<void>, fallback = "操作失败") {
    if (mutationFlight.current) return;
    const scope = pageRef.current;
    mutationFlight.current = true;
    setBusy(true);
    clearError();
    try { await action(); } catch (reason) { fail(explainError(reason, fallback), scope); }
    finally { mutationFlight.current = false; setBusy(false); }
  }

  async function runUpload(owner: QueueOwner, id: string) {
    if (!isQueueOwnerCurrent(owner)) return;
    setUploads((current) => current.map((item) => item.id === id ? { ...item, status: "uploading", progress: 0, error: undefined } : item));
    try {
      await uploadQueued(owner, id, (progress) => setUploads((current) => current.map((item) => item.id === id ? { ...item, progress } : item)));
      if (!isQueueOwnerCurrent(owner)) return;
      setUploads((current) => current.map((item) => item.id === id ? { ...item, status: "done", progress: 100 } : item));
      await load();
    } catch (reason) {
      if (!isQueueOwnerCurrent(owner)) return;
      const error = isQueuedMediaMissing(reason)
        ? "本地素材副本已丢失，请移除后重新选择。"
        : isStorageShortage(reason) ? "设备存储不足，请清理空间后重试。"
        : uploadErrorCode(reason) === "asset.upload_hash_mismatch"
          ? "本地文件与已上传内容不一致，请移除后重新选择该文件。"
          : isOfflineError(reason) ? "已保存，联网后自动重试。" : explainError(reason, "上传失败");
      setUploads((current) => current.map((item) => item.id === id ? { ...item, status: "failed", error } : item));
    }
  }

  /**
   * One whole-file body is built per upload, so a batch must not start them
   * together: 50 selected videos would need 50x the file size in cache.
   */
  async function runUploads(owner: QueueOwner, ids: string[]) {
    if (uploadLock.current || !isQueueOwnerCurrent(owner)) return;
    uploadLock.current = true;
    setUploading(true);
    try {
      for (const id of ids) {
        if (!isQueueOwnerCurrent(owner)) return;
        await runUpload(owner, id);
      }
    } finally {
      uploadLock.current = false;
      setUploading(false);
    }
  }

  async function abandonUpload(item: Upload) {
    const scope = pageRef.current;
    try {
      await discardQueued(item.owner, item.id);
      setUploads((current) => current.filter((row) => row.id !== item.id));
    } catch (reason) { fail(explainError(reason, "移除失败"), scope); }
  }

  async function pickAndUpload() {
    if (picking.current || uploadLock.current || editPicking || imageEditRef.current || !canWrite) return;
    const scope = pageRef.current;
    const owner = currentQueueOwner();
    if (!owner) { fail(QUEUE_PAUSED, scope); return; }
    picking.current = true;
    setCheckingMedia(true);
    const queuedIds: string[] = [];
    try {
      clearError();
      const result = await DocumentPicker.getDocumentAsync({ multiple: true, type: ["image/*", "video/*"], copyToCacheDirectory: true });
      if (result.canceled) return;
      const files = result.assets.map((asset): PickedFile => ({
        uri: asset.uri, name: asset.name, mimeType: mediaType(asset.name) ?? "application/octet-stream", size: asset.size ?? 0,
      }));
      const warnings = await inspectPickedFiles(files);
      assertQueueOwner(owner);
      if (warnings.length) {
        const confirmed = await confirm({
          title: "素材检查提示",
          message: summarizeMediaWarnings(warnings),
          confirmLabel: "仍然上传",
          cancelLabel: "重新选择",
        });
        if (!confirmed) return;
      }
      for (const file of files) {
        const id = `${Date.now()}-${++uploadSequence.current}`;
        let stored: { uri: string; size: number };
        try {
          stored = await persistPickedFile(owner, id, file);
        } catch (reason) {
          if (isQueueOwnerCurrent(owner)) fail(explainError(reason, `无法保存 ${file.name}，请检查设备存储后重新选择。`), scope);
          continue;
        }
        try {
          await enqueue(owner, { kind: "upload", id, projectId: project.id, uri: stored.uri, name: file.name, mimeType: file.mimeType, size: stored.size, managed: true, createdAt: Date.now() });
        } catch (reason) {
          await removeManagedMedia(stored.uri);
          throw reason;
        }
        if (!isQueueOwnerCurrent(owner)) return;
        setUploads((current) => [...current, { owner, id, file: { ...file, uri: stored.uri, size: stored.size }, progress: 0, status: "uploading" }]);
        queuedIds.push(id);
      }
      if (queuedIds.length) {
        setCheckingMedia(false);
        await runUploads(owner, queuedIds);
      }
    } catch (reason) { if (isQueueOwnerCurrent(owner)) fail(reason instanceof MediaPreflightError ? reason.message : explainError(reason, "选择文件失败"), scope); }
    finally { picking.current = false; setCheckingMedia(false); }
  }

  /**
   * The editor applies orientation, size and format locally before this method
   * runs. Its outputs then enter the same preflight/persist/enqueue path as an
   * ordinary pick; the only difference is that the source copy is kept alive
   * until the editor closes so a failed handoff can be retried byte-for-byte.
   */
  function editWorkspaceWritable(projectId: string): boolean {
    const workspace = detailRef.current;
    return canWriteRef.current && workspace?.id === projectId &&
      (workspace.effective_role === "owner" || workspace.effective_role === "admin" || workspace.effective_role === "member");
  }

  function editFailureMessage(reason: unknown): string {
    if (isStorageShortage(reason) || isOutOfSpaceError(reason)) return "设备存储不足，请清理空间后重试。";
    if (reason instanceof MediaPreflightError) return reason.message;
    if (reason instanceof Error && reason.message) return reason.message;
    return explainError(reason, "准备上传失败");
  }

  function closeImageEdit() {
    imageEditRef.current = null;
    setImageEdit(null);
    const node = materialHeading.current ? findNodeHandle(materialHeading.current) : null;
    if (node != null) AccessibilityInfo.setAccessibilityFocus(node);
    AccessibilityInfo.announceForAccessibility("已关闭图片编辑");
  }

  async function pickForEdit() {
    if (picking.current || uploadLock.current || checkingMedia || editPicking || imageEditRef.current || !canWrite) return;
    const owner = currentQueueOwner();
    const scope = pageRef.current;
    if (!owner) { fail(QUEUE_PAUSED, scope); return; }
    const projectId = project.id;
    const contextCurrent = () => mounted.current && !uploadLock.current &&
      pageRef.current === "project" && sectionRef.current === "materials" &&
      projectId === project.id && isQueueOwnerCurrent(owner) && editWorkspaceWritable(projectId);
    picking.current = true;
    setEditPicking(true);
    let pickedUris: string[] = [];
    let opened = false;
    try {
      clearError();
      const result = await DocumentPicker.getDocumentAsync({
        multiple: true,
        type: ["image/jpeg", "image/png"],
        copyToCacheDirectory: true,
      });
      if (result.canceled) return;
      if (!result.assets.length) return;
      pickedUris = result.assets.map((asset) => asset.uri);
      if (!contextCurrent()) { await removePickedCacheUris(pickedUris); return; }
      const files: PickedFile[] = [];
      for (const asset of result.assets) {
        try {
          files.push({ uri: asset.uri, name: asset.name, mimeType: imageEditMime(asset.name), size: asset.size ?? 0 });
        } catch (reason) {
          const message = reason instanceof Error ? reason.message : IMAGE_EDIT_BAD_FORMAT;
          await removePickedCacheUris(pickedUris);
          fail(`${asset.name}：${message}`, scope);
          return;
        }
      }
      if (!contextCurrent()) { await removePickedCacheUris(pickedUris); return; }
      handoffState.current = null;
      const session: ImageEditSession = { id: ++imageEditSequence.current, projectId, owner, files };
      imageEditRef.current = session;
      setImageEdit(session);
      opened = true;
    } catch (reason) {
      if (!opened) await removePickedCacheUris(pickedUris);
      if (mounted.current && isQueueOwnerCurrent(owner)) {
        fail(reason instanceof MediaPreflightError ? reason.message : explainError(reason, "选择文件失败"), scope);
      }
    } finally {
      picking.current = false;
      if (mounted.current) setEditPicking(false);
    }
  }

  /**
   * Persist and enqueue the prepared bytes only after the editor's preview was
   * confirmed. `keepSource` makes an enqueue failure retryable; a lost
   * project/page/permission/session aborts between persist and enqueue and
   * removes the managed copy that no queue entry owns yet.
   */
  async function handoffEdited(
    session: ImageEditSession,
    results: PreparedImageEdit[],
    isCurrent: () => boolean,
  ): Promise<"queued" | "cancelled" | "failed"> {
    const scope = pageRef.current;
    const current = () => mounted.current &&
      imageEditRef.current?.id === session.id &&
      session.projectId === project.id &&
      pageRef.current === "project" && sectionRef.current === "materials" &&
      isQueueOwnerCurrent(session.owner) && editWorkspaceWritable(session.projectId) &&
      isCurrent();
    if (!results.length || !current()) return "cancelled";
    if (uploadLock.current || picking.current) {
      fail("请等待当前上传结束后重试。", scope);
      return "failed";
    }
    if (handoffFlight.current) return "failed";
    clearError();
    handoffFlight.current = true;
    setCheckingMedia(true);

    let flight = handoffState.current;
    if (!flight || flight.session !== session.id || flight.batch !== results) {
      flight = { session: session.id, batch: results, entries: new Map(), confirmed: false };
      handoffState.current = flight;
    }
    const newIds: string[] = [];
    try {
      if (!flight.confirmed) {
        const warnings = await inspectPickedFiles(results.map((result) => result.file));
        assertQueueOwner(session.owner);
        if (!current()) return "cancelled";
        if (warnings.length) {
          const confirmed = await confirm({
            title: "素材检查提示",
            message: summarizeMediaWarnings(warnings),
            confirmLabel: "仍然上传",
            cancelLabel: "重新选择",
          });
          if (!confirmed) return "cancelled";
        }
        if (!current()) return "cancelled";
        flight.confirmed = true;
      }

      for (const result of results) {
        if (flight.entries.has(result)) continue;
        if (!current()) return "cancelled";
        const id = `${Date.now()}-${++uploadSequence.current}`;
        const stored = await persistPickedFile(session.owner, id, result.file, { keepSource: true });
        if (!current()) {
          await removeManagedMedia(stored.uri);
          return "cancelled";
        }
        try {
          await enqueue(session.owner, {
            kind: "upload",
            id,
            projectId: session.projectId,
            uri: stored.uri,
            name: result.file.name,
            mimeType: result.file.mimeType,
            size: stored.size,
            managed: true,
            createdAt: Date.now(),
          });
        } catch (reason) {
          await removeManagedMedia(stored.uri);
          throw reason;
        }
        flight.entries.set(result, id);
        newIds.push(id);
        if (!current()) return "cancelled";
        setUploads((currentUploads) => [...currentUploads, {
          owner: session.owner,
          id,
          file: { ...result.file, uri: stored.uri, size: stored.size },
          progress: 0,
          status: "uploading",
        }]);
      }
      return "queued";
    } catch (reason) {
      const message = editFailureMessage(reason);
      if (current()) fail(message, scope);
      throw new Error(message);
    } finally {
      if (newIds.length) void runUploads(session.owner, newIds);
      handoffFlight.current = false;
      if (mounted.current) setCheckingMedia(false);
    }
  }

  async function createJob() {
    if (jobFlight.current || !canWrite || !detail || !selected.length || picking.current || editPicking || uploadLock.current || checkingMedia || uploading || handoffFlight.current) return;
    const owner = currentQueueOwner();
    if (!owner) { fail(QUEUE_PAUSED, pageRef.current); return; }
    const scope = pageRef.current;
    jobFlight.current = true;
    setCreating(true);
    clearError();
    const ids = selected.map((asset) => asset.id);
    const signature = JSON.stringify([profile, [...ids].sort()]);
    const attempt = jobAttempt.current?.signature === signature ? jobAttempt.current : { signature, key: newIdempotencyKey() };
    jobAttempt.current = attempt;
    try {
      const job = await client.createJob(project.id, profile, ids, attempt.key);
      if (!isQueueOwnerCurrent(owner)) return;
      jobAttempt.current = null;
      setSection("tasks");
      onJob(job.id, { assets: selected, profile, section: "tasks", assetPages, jobPages }, "job");
    } catch (reason) { fail(explainError(reason, "创建任务失败"), scope); }
    finally { jobFlight.current = false; setCreating(false); }
  }

  function choose(assets: Asset[], imagesOnly = false) {
    try { setSelected(selectWorkspaceAssets(selected, assets, imagesOnly)); clearError(); }
    catch (reason) { Alert.alert("无法选择素材", explainError(reason, "请检查已选素材")); }
  }

  function requestPage(candidate: PageRequest) {
    if (pendingPage.current || candidate.projectId !== project.id) return;
    pendingPage.current = candidate;
    setLoadingPage(candidate);
    setFailedPage(null);
    clearError();
    void load();
  }

  function pageControls(kind: "assets" | "jobs", pages: string[], next: string | null) {
    if (pages.length === 1 && !next && !loadingPage && !failedPage) return null;
    const move = (cursor?: string) => {
      if (cursor && pages.includes(cursor)) return;
      requestPage({ kind, stack: cursor ? [...pages, cursor] : pages.slice(0, -1), projectId: project.id });
    };
    return <View>
      <View style={styles.rowHeader}>
        <Button tone="ghost" label="上一页" disabled={!!loadingPage || pages.length === 1} onPress={() => move()} />
        <Text style={textStyles.muted}>第 {pages.length} 页</Text>
        <Button tone="ghost" label="下一页" disabled={!!loadingPage || !next || pages.includes(next)} onPress={() => { if (next) move(next); }} />
      </View>
      {loadingPage?.kind === kind ? <Text accessibilityLiveRegion="polite" style={textStyles.muted}>正在加载第 {loadingPage.stack.length} 页…</Text> : null}
      {failedPage?.kind === kind ? <>
        <Text accessibilityRole="alert" style={textStyles.error}>{error}</Text>
        <Button tone="ghost" label="重试翻页" onPress={() => requestPage(failedPage)} />
      </> : null}
    </View>;
  }

  if (!page) return null;

  const selectedIds = new Set(selected.map((asset) => asset.id));
  const visibleAssets = detail
    ? arrangeAssets(detail.assets, { query: assetQuery, filter: assetFilter, sort: assetPrefs.sort, direction: assetPrefs.direction, selected: selectedIds })
    : [];
  const assetSortLabel = ASSET_SORTS.find((option) => option.id === assetPrefs.sort)?.label ?? "";
  const assetsFiltered = assetQuery.trim().length > 0 || assetFilter !== "all";
  const clearAssetFilters = () => { setAssetQuery(""); setAssetFilter("all"); };
  const refreshProject = () => {
    setRefreshing(true);
    void load().finally(() => setRefreshing(false));
  };
  const assetColumns = assetPrefs.view === "small" ? 3 : 2;
  const tileWidth = Math.max(64, Math.floor((layout.contentWidth - spacing.lg * 2 - 2 - GRID_GAP * (assetColumns - 1)) / assetColumns));
  const confirmDelete = async (asset: Asset) => {
    const confirmed = await confirm({
      title: "删除素材",
      message: `确定删除「${asset.filename}」？`,
      confirmLabel: "删除",
      destructive: true,
    });
    if (!confirmed) return;
    await mutate(async () => {
      await client.deleteAsset(asset.id);
      setSelected((items) => items.filter((item) => item.id !== asset.id));
      await load();
    }, "删除失败，请稍后重试。");
  };
  const removeProject = async () => {
    const confirmed = await confirm({
      title: "删除项目",
      message: "确定删除此项目？此操作无法撤销。",
      confirmLabel: "删除",
      destructive: true,
    });
    if (!confirmed) return;
    await mutate(async () => { await client.deleteProject(project.id); onNavigateRoot("projects"); });
  };
  const removeMember = async (member: ProjectMember) => {
    const confirmed = await confirm({
      title: "移除成员",
      message: `确定移除 ${member.email}？`,
      confirmLabel: "移除",
      destructive: true,
    });
    if (!confirmed) return;
    await mutate(async () => { await client.removeMember(project.id, member.user_id); await loadMembers(); });
  };
  const tileFor = (asset: Asset) => {
    const active = selectedIds.has(asset.id);
    const disabled = !canWrite || asset.status !== "READY";
    const label = active ? "已选" : ASSET_STATUS_LABELS[asset.status];
    return <View key={asset.id} style={[styles.assetTile, { width: tileWidth }, active && styles.selected]}>
      <Pressable
        accessibilityLabel={`${asset.filename}，${label}`}
        accessibilityRole={canWrite ? "checkbox" : undefined}
        accessibilityState={canWrite ? { checked: active, disabled: asset.status !== "READY" } : undefined}
        disabled={disabled}
        onPress={() => choose([asset])}
      >
        <AssetThumbnail asset={asset} />
        {canWrite ? <View style={[styles.tick, active && styles.tickActive]}>
          <Text style={[styles.tickText, active && { color: theme.onAccent }]}>{active ? "✓" : ""}</Text>
        </View> : null}
        {asset.status === "FAILED" ? <View style={styles.failedBadge}><Text style={styles.failedBadgeText}>上传失败</Text></View> : null}
      </Pressable>
      {assetPrefs.view === "large" ? <View style={styles.assetCaption}>
        <Text numberOfLines={1} style={styles.assetName}>{asset.filename}</Text>
        <Text style={[textStyles.muted, textStyles.numeric]}>{formatSize(asset.size)}</Text>
      </View> : null}
      <View style={[styles.assetFooter, assetPrefs.view === "small" && styles.assetFooterSmall]}>
        <Text numberOfLines={1} style={[textStyles.muted, { flex: 1 }, assetPrefs.view === "small" && { fontSize: 11, lineHeight: 15 }]}>{label}</Text>
        {canWrite ? <Pressable
          accessibilityLabel={`删除 ${asset.filename}`}
          accessibilityRole="button"
          hitSlop={8}
          onPress={() => void confirmDelete(asset)}
          style={styles.assetDelete}
        >
          <Text style={textStyles.error}>删除</Text>
        </Pressable> : null}
      </View>
    </View>;
  };
  const rowFor = (asset: Asset) => {
    const active = selectedIds.has(asset.id);
    const disabled = !canWrite || asset.status !== "READY";
    const label = active ? "已选" : ASSET_STATUS_LABELS[asset.status];
    return <View key={asset.id} style={[styles.assetRow, active && styles.selectedRow]}>
      <Pressable
        accessibilityLabel={`${asset.filename}，${label}`}
        accessibilityRole={canWrite ? "checkbox" : undefined}
        accessibilityState={canWrite ? { checked: active, disabled: asset.status !== "READY" } : undefined}
        disabled={disabled}
        onPress={() => choose([asset])}
        style={styles.assetRowPick}
      >
        {canWrite ? <View style={[styles.tickBox, active && styles.tickBoxActive]}>
          <Text style={[styles.tickText, active && { color: theme.onAccent }]}>{active ? "✓" : ""}</Text>
        </View> : null}
        <View style={styles.assetRowThumb}><AssetThumbnail asset={asset} fill /></View>
        <View style={{ flex: 1, minWidth: 0, gap: 2 }}>
          <Text numberOfLines={1} style={styles.assetName}>{asset.filename}</Text>
          {assetPrefs.view === "detail" ? <>
            <Text style={[textStyles.muted, textStyles.numeric]}>大小 {formatSize(asset.size)}</Text>
            <Text style={textStyles.muted}>状态 {label}</Text>
          </> : <Text style={[textStyles.muted, textStyles.numeric]}>{formatSize(asset.size)} · {label}</Text>}
        </View>
      </Pressable>
      {canWrite ? <Pressable
        accessibilityLabel={`删除 ${asset.filename}`}
        accessibilityRole="button"
        hitSlop={8}
        onPress={() => void confirmDelete(asset)}
        style={styles.assetDelete}
      >
        <Text style={textStyles.error}>删除</Text>
      </Pressable> : null}
    </View>;
  };

  const managementTitle = managementSection === "members" ? "成员" : managementSection === "settings" ? "项目设置" : detail && !canManage ? "成员" : "项目管理";
  return (
    <Screen scroll scrollReset={scrollReset} title={page === "configure" ? "配置重建" : page === "project-management" ? managementTitle : detail?.name ?? project.name}
      onBack={onBack} onRefresh={page === "project" ? refreshProject : undefined}
      refreshing={refreshing}
      backLabel={page === "configure" ? "返回素材" : page === "project" ? backLabel : "返回项目"}
      toolbar={page === "project" ? <ScrollView
        accessibilityLabel="项目分区"
        accessibilityRole="tablist"
        contentContainerStyle={styles.tabs}
        horizontal
        showsHorizontalScrollIndicator={false}
        style={styles.tabsScroll}
      >
        {PROJECT_SECTIONS.map((item) => <Pressable key={item.value} accessibilityLabel={item.label} accessibilityRole="tab" accessibilityState={{ selected: section === item.value }} style={[styles.tab, section === item.value && styles.tabActive]} onPress={() => setSection(item.value)}><Text style={section === item.value ? styles.tabTextActive : styles.tabText}>{item.label}</Text></Pressable>)}
        <Pressable accessibilityLabel="成员" accessibilityRole="tab" accessibilityState={{ selected: false }} style={styles.tab} onPress={() => onManagement("members")}><Text style={styles.tabText}>成员</Text></Pressable>
        {canManage ? <Pressable accessibilityLabel="项目设置" accessibilityRole="tab" accessibilityState={{ selected: false }} style={styles.tab} onPress={() => onManagement("settings")}><Text style={styles.tabText}>设置</Text></Pressable> : null}
      </ScrollView> : undefined}
      footer={page === "project" && section === "materials" && canWrite ? <View style={styles.selectionBar}>
        <View style={{ flex: 1, minWidth: 0, gap: 2 }}>
          <Text accessibilityLiveRegion="polite" style={textStyles.body}>已选 {selected.length} 个</Text>
          <Text style={[textStyles.muted, textStyles.numeric]}>{(selectionBytes(selected) / 1024 ** 2).toFixed(1)} MiB</Text>
        </View>
        <Button disabled={!selected.length} label="配置重建" onPress={onConfigure} />
      </View> : null}>
      {errorVisible ? <Card>
        <ErrorText>{error}</ErrorText>
        <Button label="刷新项目" onPress={() => void load()} tone="ghost" />
      </Card> : null}
        {page === "project" && detail ? <View style={styles.projectHeader}>
          <View style={styles.projectMeta}>
            <Chip label={ROLE_LABEL[detail.effective_role]} />
            <Text style={textStyles.muted}>{detail.asset_count} 个素材 · {detail.job_count} 个任务</Text>
          </View>
          <Pressable accessibilityRole="button" style={styles.action} onPress={() => onManagement()}>
            <Text style={styles.link}>{canManage ? "项目管理" : "查看成员"}</Text>
          </Pressable>
        </View> : !detail && !errorVisible ? <Text style={textStyles.muted}>加载中…</Text> : null}
        {page === "project-management" && canManage && managementSection !== "members" ? <Card style={FORM_WIDTH}>
          <Text accessibilityRole="header" style={textStyles.heading}>项目设置</Text>
          <Text style={textStyles.muted}>名称会在所有成员的设备上同步。</Text>
          <Field label="项目名称" value={name} onChangeText={setName} />
          <Button disabled={busy || !name.trim() || name.trim() === detail?.name} label="保存名称" onPress={() => void mutate(async () => { await client.updateProject(project.id, name.trim()); await load(); })} />
          <Button disabled={busy} label="删除项目" variant="destructive" onPress={() => void removeProject()} />
        </Card> : null}
        {page === "project-management" && detail && managementSection !== "settings" ? <Card style={FORM_WIDTH}>
          <Text accessibilityRole="header" style={textStyles.heading}>成员</Text>
          <Text style={textStyles.muted}>所有成员的权限与邀请状态。</Text>
          {membersError ? <><ErrorText>{membersError}</ErrorText><Button tone="ghost" label="重试加载成员" onPress={() => void loadMembers()} /></> : null}
          {members.map((member) => <View key={member.user_id} style={{ paddingVertical: 8 }}>
            <Text style={textStyles.body}>{member.email} · {member.role}</Text>
            {canManage && member.role !== "owner" ? <>
              <Button disabled={busy} tone="ghost" label={member.role === "member" ? "改为查看者" : "改为成员"} onPress={() => void mutate(async () => { await client.updateMemberRole(project.id, member.user_id, member.role === "member" ? "viewer" : "member"); await loadMembers(); })} />
              <Button disabled={busy} tone="ghost" label="移除成员" onPress={() => void removeMember(member)} />
            </> : null}
          </View>)}
          {canManage ? <>
            <Field label="成员邮箱" value={email} onChangeText={setEmail} />
            <Pressable accessibilityRole="button" style={styles.roleChoice} onPress={() => setRole(role === "member" ? "viewer" : "member")}><Text style={textStyles.body}>角色：{ROLE_LABEL[role]}（点击切换）</Text></Pressable>
            <Button disabled={busy || !email.trim()} label="签发邀请" onPress={() => void mutate(async () => {
              const context = invitationContext.current;
              setIssuedInvitation(null);
              setInviteNotice("");
              const added = await client.addMember(project.id, email.trim(), role);
              if (context !== invitationContext.current) return;
              setEmail("");
              if (added.status === "member") setInviteNotice("该账号已是项目成员，可在成员列表调整角色。");
              else if (added.claim_code) setIssuedInvitation({ email: added.email, code: added.claim_code });
              else setInviteNotice("当前服务端版本无法提供领取码。请在升级后重新签发邀请。");
            }, "签发邀请失败")} />
            {inviteNotice ? <Text accessibilityLiveRegion="polite" style={textStyles.muted}>{inviteNotice}</Text> : null}
            {issuedInvitation ? <View>
              <Text accessibilityLiveRegion="polite" style={textStyles.body}>请将领取码交给 {issuedInvitation.email}。领取码 7 天内有效，仅可使用一次。</Text>
              <Text selectable style={textStyles.body}>{issuedInvitation.code}</Text>
            </View> : null}
          </> : null}
        </Card> : null}
        {page === "project" && section === "materials" && detail ? <Card>
          <View style={styles.rowHeader}>
            <NativeText
              accessibilityRole="header"
              ref={materialHeading}
              style={[textStyles.heading, { fontSize: 16 * scale, lineHeight: 19 * scale, letterSpacing: -0.16 }]}
            >素材</NativeText>
          </View>
          <CollectionToolbar
            direction={assetPrefs.direction}
            filter={assetFilter}
            filters={ASSET_FILTERS}
            onDirection={() => updateAssetPrefs({ ...assetPrefs, direction: assetPrefs.direction === "asc" ? "desc" : "asc" })}
            onFilter={setAssetFilter}
            onSearch={setAssetQuery}
            onSort={(value) => updateAssetPrefs({ ...assetPrefs, sort: value, direction: defaultDirection(ASSET_SORTS, value) })}
            onView={(value) => updateAssetPrefs({ ...assetPrefs, view: value })}
            search={assetQuery}
            searchLabel="搜索文件名"
            searchPlaceholder="搜索文件名"
            sort={assetPrefs.sort}
            sorts={ASSET_SORTS}
            view={assetPrefs.view}
            views={ASSET_VIEWS}
          />
          {assetPrefsError ? <Text accessibilityRole="alert" style={textStyles.error}>{assetPrefsError}</Text> : null}
          {canWrite ? <>
            <Button
              tone="ghost"
              disabled={checkingMedia || uploading || editPicking || imageEdit !== null}
              label={checkingMedia ? "正在检查素材…" : uploading ? "正在上传…" : "选择图片或视频上传"}
              onPress={pickAndUpload}
            />
            <Button
              tone="ghost"
              disabled={checkingMedia || uploading || editPicking || imageEdit !== null}
              label={editPicking ? "正在选择图片…" : "编辑后上传图片"}
              onPress={() => void pickForEdit()}
            />
          </> : null}
          {imageEdit ? <ImageEditPanel
            files={imageEdit.files}
            key={imageEdit.id}
            onCancel={closeImageEdit}
            onHandoff={(results, isCurrent) => handoffEdited(imageEdit, results, isCurrent)}
            sessionId={imageEdit.id}
          /> : null}
          {canWrite ? <Text style={textStyles.muted}>一组 JPG / PNG 图片或一个视频。单文件 ≤ 5 GiB，单任务 ≤ 8 GiB。</Text> : null}
          {canWrite && (selected.length > 0 || detail.assets.some((asset) => asset.status === "READY")) ? <View style={styles.rowHeader}>
            {detail.assets.some((asset) => asset.status === "READY") ? <Button tone="ghost" label="全选本页图片" onPress={() => choose(detail.assets, true)} /> : null}
            <Button tone="ghost" disabled={!selected.length} label="清空选择" onPress={() => setSelected([])} />
          </View> : null}
          {uploads.map((item) => <UploadRow
            item={item}
            key={item.id}
            onRemove={() => void abandonUpload(item)}
            onRetry={() => { if (!imageEditRef.current && !checkingMedia && !editPicking && !picking.current) void runUploads(item.owner, [item.id]); }}
            uploading={uploading || checkingMedia || editPicking || imageEdit !== null}
          />)}
          {!detail.assets.length && !uploads.length ? <Text style={textStyles.muted}>暂无素材</Text> : null}
          {detail.assets.length > 0 && !detail.assets.some((asset) => asset.status === "READY") ? <Text style={textStyles.muted}>本页素材尚未处理完成，暂时不能选择。</Text> : null}
          {detail.assets.length > 0 && visibleAssets.length === 0 ? <CollectionEmpty empty="暂无素材" filtered={assetsFiltered} onClear={clearAssetFilters} /> : null}
          {visibleAssets.length > 0 ? (assetPrefs.view === "list" || assetPrefs.view === "detail"
            ? <View style={styles.assetRows}>{visibleAssets.map((asset) => rowFor(asset))}</View>
            : <View style={[styles.assetGrid, { columnGap: GRID_GAP, rowGap: GRID_GAP }]}>{visibleAssets.map((asset) => tileFor(asset))}</View>) : null}
          {detail.asset_count > 0 ? <CollectionFooter
            direction={assetPrefs.direction}
            noun="张素材"
            shown={visibleAssets.length}
            sortLabel={assetSortLabel}
            total={detail.asset_count}
          /> : null}
          {pageControls("assets", assetPages, detail.nextAssetCursor)}
        </Card> : null}
        {page === "configure" ? <Card style={FORM_WIDTH}>
          <Text style={textStyles.body}>已选 {selected.length} 个 · {(selectionBytes(selected) / 1024 ** 2).toFixed(1)} MiB</Text>
          <Text accessibilityRole="header" style={textStyles.heading}>重建路线</Text>
          {PROFILES.map((value) => {
            const option = RECONSTRUCTION_PROFILES[value];
            return (
              <Pressable key={value} accessibilityRole="radio" accessibilityState={{ checked: profile === value }} style={[styles.route, profile === value && styles.routeActive]} onPress={() => setProfile(value)}>
                <Text style={profile === value ? styles.link : textStyles.body}>{option.title} · {value.toUpperCase()}</Text>
                <Text style={textStyles.muted}>{option.description} · 最多 {option.frames} 帧</Text>
              </Pressable>
            );
          })}
          <View style={styles.workerStatus}>
            <View style={[styles.statusDot, { backgroundColor: workerOnline === true ? theme.success : workerOnline === false ? theme.warning : theme.muted }]} />
            <Text style={workerOnline === true ? styles.online : textStyles.muted}>
              {workerOnline === true ? "计算节点在线" : workerOnline === false ? "计算节点离线，提交后排队" : "计算节点状态未知"}
            </Text>
          </View>
          {!selected.length ? <Text style={textStyles.muted}>请返回素材列表选择要重建的文件。</Text> : null}
          {detail && !canWrite ? <Text style={textStyles.muted}>当前权限不允许创建任务，请返回素材页。</Text> : null}
          {checkingMedia || uploading ? <Text style={textStyles.muted}>请等待素材上传完成。</Text> : null}
          <Button accessibilityLabel="开始重建" disabled={creating || !canWrite || !selected.length || checkingMedia || uploading} label={creating ? "正在创建…" : "开始重建"} onPress={createJob} />
        </Card> : null}
        {page === "project" && section !== "materials" && detail ? <Card>
          <Text accessibilityRole="header" style={textStyles.heading}>{section === "tasks" ? "任务" : "结果"}</Text>
          {section === "results" ? <Text style={textStyles.muted}>结果按任务页显示。</Text> : null}
          {section === "tasks" && !detail.jobs.length ? <Text style={textStyles.muted}>还没有任务。选择素材和路线后开始重建。</Text> : null}
          {section === "results" && !detail.jobs.some((job) => job.status === "SUCCEEDED" && job.reconstruction_id) ? <><Text style={textStyles.muted}>本页暂无重建结果</Text><Button tone="ghost" label="查看任务" onPress={() => setSection("tasks")} /></> : null}
          {detail.jobs.filter((job) => section === "tasks" || (job.status === "SUCCEEDED" && job.reconstruction_id)).map((job) => <Pressable accessibilityRole="button" key={job.id} onPress={() => onJob(job.id, { assets: selected, profile, section, assetPages, jobPages }, section === "results" ? "result" : "job")} style={styles.jobRow}>
            <View style={{ flex: 1, minWidth: 0, gap: 6 }}>
              <View style={styles.rowBetween}>
                <Text style={textStyles.body}>{RECONSTRUCTION_PROFILES[job.profile].title}</Text>
                <StatusChip status={job.status} label={JOB_STATUS_LABELS[job.status]} />
              </View>
              <Text style={[textStyles.muted, textStyles.numeric]}>{formatDateTime(job.created_at)}</Text>
            </View>
            <Text aria-hidden style={styles.chevron}>›</Text>
          </Pressable>)}
          {pageControls("jobs", jobPages, detail.nextJobCursor)}
        </Card> : null}
    </Screen>
  );
}

function UploadRow({ item, uploading, onRetry, onRemove }: {
  item: Upload;
  uploading: boolean;
  onRetry: () => void;
  onRemove: () => void;
}) {
  const { theme } = useAppearance();
  const textStyles = useTextStyles();
  const reduced = useReducedMotion();
  const fill = useSharedValue(item.progress / 100);
  useEffect(() => {
    springTo(fill, item.progress / 100, "settle", 0, reduced, true);
  }, [fill, item.progress, reduced]);
  const fillStyle = useAnimatedStyle(() => ({ transform: [{ scaleX: fill.value }] }));
  const statusLabel = item.status === "failed" ? "失败" : item.status === "done" ? "完成" : "上传中";
  return <View style={{ gap: 6 }}>
    <Text style={textStyles.muted}>{item.file.name} · {statusLabel} · {item.progress}%</Text>
    <View
      accessible
      accessibilityLabel={`${item.file.name} 上传进度`}
      accessibilityRole="progressbar"
      accessibilityValue={{ min: 0, max: 100, now: item.progress }}
      style={{ backgroundColor: theme.bgDeep, borderRadius: radii.full, height: 6, overflow: "hidden" }}
    >
      <Animated.View style={[{
        backgroundColor: theme.accent,
        height: 6,
        transformOrigin: "left",
        width: "100%",
      }, fillStyle]} />
    </View>
    {item.error ? <Text style={textStyles.error}>{item.error}</Text> : null}
    {item.status === "failed" ? <Button disabled={uploading} label="重试上传" onPress={onRetry} tone="ghost" /> : null}
    {item.status === "failed" ? <Button label="移除此项" onPress={onRemove} tone="ghost" /> : null}
  </View>;
}

function createStyleCache<T>(create: (theme: Palette) => T): (theme: Palette) => T {
  const cache = new WeakMap<Palette, T>();
  return (theme) => {
    const cached = cache.get(theme);
    if (cached) return cached;
    const styles = create(theme);
    cache.set(theme, styles);
    return styles;
  };
}

const stylesFor = createStyleCache((theme: Palette) => StyleSheet.create({
  tabsScroll: { borderBottomColor: theme.divider, borderBottomWidth: 1 },
  tabs: { flexDirection: "row", gap: spacing.xl, paddingHorizontal: spacing.lg },
  tab: { minHeight: 44, minWidth: 44, alignItems: "center", justifyContent: "center", paddingHorizontal: spacing.sm, borderBottomWidth: 2, borderBottomColor: "transparent" },
  tabActive: { borderBottomColor: theme.accent },
  tabText: { color: theme.muted, fontSize: 14, lineHeight: 21, fontWeight: "500" },
  tabTextActive: { color: theme.fg, fontSize: 14, lineHeight: 21, fontWeight: "600" },
  projectHeader: { flexDirection: "row", alignItems: "center", flexWrap: "wrap", gap: spacing.sm, justifyContent: "space-between" },
  projectMeta: { flexDirection: "row", alignItems: "center", flexWrap: "wrap", gap: spacing.sm, minWidth: 0 },
  rowHeader: { flexDirection: "row", alignItems: "center", flexWrap: "wrap", gap: spacing.sm, justifyContent: "space-between" },
  rowBetween: { flexDirection: "row", alignItems: "center", gap: spacing.sm, justifyContent: "space-between" },
  action: { minHeight: 44, minWidth: 44, justifyContent: "center", alignItems: "center", paddingHorizontal: 8 },
  roleChoice: { minHeight: 44, justifyContent: "center" },
  link: { color: theme.accent, fontSize: 14, lineHeight: 21, fontWeight: "600" },
  online: { color: theme.success, fontSize: 14, lineHeight: 21 },
  chevron: { color: theme.muted, fontSize: 22, lineHeight: 26 },
  assetGrid: { flexDirection: "row", flexWrap: "wrap", justifyContent: "flex-start" },
  assetRows: { width: "100%" },
  assetRow: { flexDirection: "row", alignItems: "center", minHeight: 64, borderBottomWidth: 1, borderBottomColor: theme.divider },
  selectedRow: { backgroundColor: theme.surfaceStrong },
  assetRowPick: { flex: 1, minWidth: 0, minHeight: 64, flexDirection: "row", alignItems: "center", gap: spacing.sm, paddingVertical: 8, paddingRight: spacing.sm },
  assetRowThumb: { width: 56, height: 44, borderRadius: radii.sm, overflow: "hidden", backgroundColor: theme.bgDeep, flexShrink: 0 },
  assetTile: { overflow: "hidden", borderWidth: 1, borderColor: theme.borderSoft, borderRadius: radii.md, backgroundColor: theme.panel },
  tick: { position: "absolute", top: 6, right: 6, width: 22, height: 22, borderRadius: 11, borderWidth: 1, borderColor: theme.border, backgroundColor: theme.panel, alignItems: "center", justifyContent: "center" },
  tickActive: { borderColor: theme.accent, backgroundColor: theme.accent },
  tickBox: { width: 22, height: 22, borderRadius: 11, borderWidth: 1, borderColor: theme.border, backgroundColor: theme.panel, alignItems: "center", justifyContent: "center", flexShrink: 0 },
  tickBoxActive: { borderColor: theme.accent, backgroundColor: theme.accent },
  tickText: { color: theme.onAccent, fontSize: 13, lineHeight: 16, fontWeight: "700" },
  failedBadge: { position: "absolute", left: 4, bottom: 4, paddingHorizontal: 6, paddingVertical: 2, borderRadius: radii.sm, backgroundColor: theme.panel },
  failedBadgeText: { color: theme.danger, fontSize: 11, lineHeight: 14, fontWeight: "600" },
  assetCaption: { paddingHorizontal: 8, paddingTop: 6, gap: 2 },
  assetName: { color: theme.fg, fontSize: 14, lineHeight: 21, fontWeight: "500" },
  assetFooter: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", gap: 4, minHeight: 44, paddingHorizontal: 8, paddingVertical: 4 },
  assetFooterSmall: { paddingHorizontal: 4 },
  assetDelete: { minHeight: 44, minWidth: 44, alignItems: "flex-end", justifyContent: "center", paddingLeft: 8 },
  statusDot: { width: 8, height: 8, borderRadius: 4 },
  selectionBar: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", gap: spacing.md, paddingHorizontal: spacing.lg, paddingVertical: spacing.md },
  selected: { borderColor: theme.accent, backgroundColor: theme.surfaceStrong },
  route: { gap: 4, minHeight: 56, padding: spacing.md, borderWidth: 1, borderColor: theme.borderSoft, borderRadius: radii.lg, backgroundColor: theme.panel },
  routeActive: { borderColor: theme.accent, backgroundColor: theme.surfaceStrong },
  workerStatus: { flexDirection: "row", alignItems: "center", gap: 6 },
  jobRow: { flexDirection: "row", alignItems: "center", gap: spacing.sm, paddingVertical: spacing.md, borderBottomWidth: 1, borderBottomColor: theme.divider },
}));

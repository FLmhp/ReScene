import type { Palette } from "@rescene/design-tokens";
import {
  DEFAULT_IMAGE_EDIT,
  IMAGE_EDIT_DIRTY,
  IMAGE_EDIT_HELP,
  IMAGE_EDIT_UNCHANGED,
  imageEditFormat,
  type ImageEditOptions,
} from "@rescene/uploader";
import { useEffect, useMemo, useRef, useState } from "react";
import { AccessibilityInfo, Image, StyleSheet, View } from "react-native";

import { useAppearance } from "./appearance";
import {
  newImageEditBatchId,
  prepareImageEditFiles,
  releasePreparedImageEdits,
  removeImageEditBatch,
  removePickedImageFiles,
  type PreparedImageEdit,
} from "./imageEdit";
import { useLayout } from "./layout";
import { radii, spacing } from "./theme";
import type { PickedFile } from "./upload";
import { Select } from "./collection";
import { Button, ScaledText as Text, useTextStyles } from "./ui";

export type ImageEditOutcome = "queued" | "cancelled" | "failed";
export type ImageEditHandoff = (results: PreparedImageEdit[], isCurrent: () => boolean) => Promise<ImageEditOutcome>;

const MAX_SIDE_OPTIONS = [
  { id: "original", label: "原尺寸" },
  { id: "1600", label: "1600 px" },
  { id: "2400", label: "2400 px" },
  { id: "3200", label: "3200 px" },
] as const;
type MaxSideChoice = (typeof MAX_SIDE_OPTIONS)[number]["id"];

const FORMAT_OPTIONS = [
  { id: "original", label: "保持原格式" },
  { id: "jpeg", label: "JPG" },
  { id: "png", label: "PNG" },
] as const;

type PrimaryKind = "generate" | "generating" | "retry" | "regenerate" | "waiting" | "upload" | "uploading";

const PRIMARY_LABEL: Record<PrimaryKind, string> = {
  generate: "生成预览",
  generating: "正在生成预览…",
  retry: "重试生成",
  regenerate: "重新生成预览",
  waiting: "正在生成预览…",
  upload: "上传处理后的图片",
  uploading: "正在准备上传…",
};

function messageOf(error: unknown): string {
  return error instanceof Error && error.message ? error.message : "无法生成预览";
}

export function ImageEditPanel({ sessionId, files, onCancel, onHandoff }: {
  sessionId: number;
  files: readonly PickedFile[];
  onCancel: () => void;
  onHandoff: ImageEditHandoff;
}) {
  const { theme } = useAppearance();
  const textStyles = useTextStyles();
  const layout = useLayout();
  const wide = layout.contentWidth >= 680;
  const styles = useMemo(() => createStyles(theme, wide), [theme, wide]);

  const [options, setOptions] = useState<ImageEditOptions>({ ...DEFAULT_IMAGE_EDIT });
  const [results, setResults] = useState<PreparedImageEdit[] | null>(null);
  const [index, setIndex] = useState(0);
  const [progress, setProgress] = useState({ done: 0, total: files.length });
  const [preparing, setPreparing] = useState(false);
  const [handingOff, setHandingOff] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState("");
  const [previewErrors, setPreviewErrors] = useState<ReadonlySet<string>>(() => new Set());
  // The preview URI whose <Image> reported onLoad; stale after paging or regenerating.
  const [loadedUri, setLoadedUri] = useState<string | null>(null);

  const resultsRef = useRef<PreparedImageEdit[] | null>(null);
  const mounted = useRef(true);
  const generation = useRef(0);
  const runId = useRef(0);
  const activeRun = useRef<Promise<unknown> | null>(null);
  const handoffPromise = useRef<Promise<ImageEditOutcome> | null>(null);
  const handoffLock = useRef(false);
  const batchId = useRef("");
  if (!batchId.current) batchId.current = `${sessionId}-${newImageEditBatchId()}`;

  useEffect(() => {
    mounted.current = true;
    AccessibilityInfo.announceForAccessibility(`已打开图片编辑区，共 ${files.length} 张图片`);
    return () => {
      mounted.current = false;
      generation.current += 1;
      const run = activeRun.current;
      const handoff = handoffPromise.current;
      const prepared = resultsRef.current;
      // A native call cannot be interrupted; wait for it to release its
      // context before deleting the bytes it may still be reading.
      void (async () => {
        if (run) await run.catch(() => undefined);
        if (handoff) await handoff.catch(() => undefined);
        await releasePreparedImageEdits(prepared ?? []);
        await removePickedImageFiles(files);
        await removeImageEditBatch(batchId.current);
      })();
    };
  }, []);

  function invalidateResults(): void {
    generation.current += 1;
    const old = resultsRef.current;
    resultsRef.current = null;
    setResults(null);
    setLoadedUri(null);
    setPreviewErrors(new Set());
    if (old) void releasePreparedImageEdits(old);
  }

  function goTo(next: number): void {
    if (handingOff) return;
    setLoadedUri(null);
    setIndex(next);
  }

  function changeOptions(patch: Partial<ImageEditOptions>): void {
    if (handingOff) return;
    if ((Object.keys(patch) as (keyof ImageEditOptions)[]).every((key) => patch[key] === options[key])) return;
    const invalidating = resultsRef.current !== null || activeRun.current !== null;
    setOptions((current) => ({ ...current, ...patch }));
    invalidateResults();
    setError("");
    if (invalidating) setDirty(true);
  }

  function rotate(delta: 1 | -1): void {
    if (handingOff) return;
    const invalidating = resultsRef.current !== null || activeRun.current !== null;
    setOptions((current) => ({
      ...current,
      quarterTurns: ((current.quarterTurns + delta + 4) % 4) as ImageEditOptions["quarterTurns"],
    }));
    invalidateResults();
    setError("");
    if (invalidating) setDirty(true);
  }

  async function generate(): Promise<void> {
    if (!mounted.current || activeRun.current || handoffLock.current) return;
    const run = ++generation.current;
    const runNumber = ++runId.current;
    const snapshot: ImageEditOptions = { ...options };
    const isCurrent = () => mounted.current && generation.current === run;

    setPreparing(true);
    setDirty(false);
    setError("");
    setPreviewErrors(new Set());
    setLoadedUri(null);
    setIndex(0);
    setProgress({ done: 0, total: files.length });
    const old = resultsRef.current;
    resultsRef.current = null;
    setResults(null);
    if (old) void releasePreparedImageEdits(old);

    const task = prepareImageEditFiles(files, snapshot, batchId.current, runNumber, isCurrent, (done, total) => {
      if (isCurrent()) setProgress({ done, total });
    });
    activeRun.current = task;
    try {
      const prepared = await task;
      if (!prepared) return;
      if (!isCurrent()) {
        // The batch finished before cancellation reached its final check.
        await releasePreparedImageEdits(prepared);
        return;
      }
      resultsRef.current = prepared;
      setResults(prepared);
      AccessibilityInfo.announceForAccessibility(`预览已生成，共 ${prepared.length} 张图片`);
    } catch (failure) {
      if (isCurrent()) setError(messageOf(failure));
    } finally {
      if (activeRun.current === task) {
        activeRun.current = null;
        if (mounted.current) setPreparing(false);
      }
    }
  }

  async function handoff(): Promise<void> {
    const prepared = resultsRef.current;
    if (!prepared || !prepared.some((result) => result.changed) || preparing || handoffLock.current || previewErrors.size > 0) return;
    if (loadedUri === null || prepared[index]?.previewUri !== loadedUri) return;
    handoffLock.current = true;
    const run = generation.current;
    const isCurrent = () => mounted.current && generation.current === run && resultsRef.current === prepared;
    setHandingOff(true);
    setError("");
    let task: Promise<ImageEditOutcome>;
    try {
      task = onHandoff(prepared, isCurrent);
    } catch (failure) {
      if (isCurrent()) setError(messageOf(failure));
      handoffLock.current = false;
      setHandingOff(false);
      return;
    }
    handoffPromise.current = task;
    try {
      const outcome = await task;
      if (outcome === "queued" || outcome === "cancelled") {
        if (isCurrent()) onCancel();
        return;
      }
      if (isCurrent()) setError("未能开始上传，请重试");
    } catch (failure) {
      if (isCurrent()) setError(messageOf(failure));
    } finally {
      handoffLock.current = false;
      if (handoffPromise.current === task) handoffPromise.current = null;
      if (mounted.current) setHandingOff(false);
    }
  }

  const current = results?.[index] ?? null;
  const currentFailed = current ? previewErrors.has(current.previewUri) : false;
  const changed = results?.some((result) => result.changed) ?? false;
  const total = results?.length ?? 0;
  let kind: PrimaryKind;
  if (handingOff) kind = "uploading";
  else if (preparing) kind = "generating";
  else if (!results) kind = error ? "retry" : "generate";
  else if (previewErrors.size > 0) kind = "regenerate";
  else if (!current || loadedUri !== current.previewUri) kind = "waiting";
  else kind = "upload";
  const primaryBlocked = kind === "generating" || kind === "waiting" || kind === "uploading" || (kind === "upload" && !changed);
  const angle = `${(options.quarterTurns * 90) % 360}°`;
  const maxSide: MaxSideChoice = options.maxSide === null ? "original" : String(options.maxSide) as MaxSideChoice;
  const maxSideLabel = MAX_SIDE_OPTIONS.find((option) => option.id === maxSide)?.label ?? "";
  const formatLabel = FORMAT_OPTIONS.find((option) => option.id === options.format)?.label ?? "";

  return <View accessibilityLabel="编辑后上传图片" style={styles.panel}>
    <View style={{ gap: 2 }}>
      <Text accessibilityRole="header" style={textStyles.heading}>编辑后上传图片</Text>
      <Text style={textStyles.muted}>选中的 {files.length} 张图片将按同一组设置处理。</Text>
    </View>

    <View style={styles.layout}>
      <View style={styles.column}>
        <View style={styles.previewFrame}>
          {current ? <>
            <Image
              accessibilityLabel={`预览 ${current.plan.name}`}
              accessibilityRole="image"
              accessible
              key={current.previewUri}
              onError={() => {
                if (resultsRef.current !== results) return;
                setLoadedUri(null);
                setPreviewErrors((errors) => new Set(errors).add(current.previewUri));
              }}
              onLoad={() => {
                if (resultsRef.current !== results) return;
                setLoadedUri(current.previewUri);
                setPreviewErrors((errors) => {
                  if (!errors.has(current.previewUri)) return errors;
                  const next = new Set(errors);
                  next.delete(current.previewUri);
                  return next;
                });
              }}
              resizeMode="contain"
              source={{ uri: current.previewUri }}
              style={[styles.previewImage, currentFailed && { opacity: 0 }]}
            />
            {currentFailed ? <Text accessibilityRole="alert" style={[textStyles.error, styles.previewOverlay]}>预览无法显示</Text> : null}
          </> : <Text accessibilityLiveRegion="polite" style={[textStyles.muted, styles.placeholder]}>
            {dirty ? IMAGE_EDIT_DIRTY : preparing ? "正在生成预览…" : error ? "预览生成失败" : "生成预览后可在此查看结果。"}
          </Text>}
        </View>
        {current ? <View accessibilityLiveRegion="polite" style={{ gap: 2 }}>
          <Text numberOfLines={1} style={textStyles.body}>{current.plan.name}</Text>
          {total < 2 ? <Text style={[textStyles.muted, textStyles.numeric]}>第 {index + 1} / {total} 张</Text> : null}
          <Text style={[textStyles.muted, textStyles.numeric]}>原 {current.sourceWidth} × {current.sourceHeight} · {imageEditFormat(current.sourceMimeType)}</Text>
          <Text style={[textStyles.muted, textStyles.numeric]}>结果 {current.plan.width} × {current.plan.height} · {imageEditFormat(current.plan.mimeType)}</Text>
          {!current.changed ? <Text style={textStyles.muted}>无需处理</Text> : null}
        </View> : null}
        {results && total >= 2 ? <View style={styles.pager}>
          <View style={styles.iconSlot}><Button compact tone="ghost" disabled={index <= 0 || handingOff} label="‹" accessibilityLabel="上一张" onPress={() => goTo(Math.max(0, index - 1))} /></View>
          <Text accessibilityLiveRegion="polite" style={[textStyles.muted, textStyles.numeric, styles.position]}>第 {index + 1} / {total} 张</Text>
          <View style={styles.iconSlot}><Button compact tone="ghost" disabled={index >= total - 1 || handingOff} label="›" accessibilityLabel="下一张" onPress={() => goTo(Math.min(total - 1, index + 1))} /></View>
        </View> : null}
      </View>

      <View style={styles.column}>
        <View style={styles.rotation}>
          <Text style={styles.label}>旋转</Text>
          <View style={styles.iconSlot}><Button compact tone="ghost" disabled={handingOff} label="↶" accessibilityLabel="向左旋转 90°" onPress={() => rotate(-1)} /></View>
          <View style={styles.iconSlot}><Button compact tone="ghost" disabled={handingOff} label="↷" accessibilityLabel="向右旋转 90°" onPress={() => rotate(1)} /></View>
          <Text accessibilityLiveRegion="polite" style={[textStyles.muted, textStyles.numeric]}>旋转角度：{angle}</Text>
        </View>

        <View style={styles.selects}>
          <View style={styles.selectItem}>
            <Text style={styles.label}>最长边</Text>
            <Select
              disabled={handingOff}
              flex={0}
              label="最长边"
              onChange={(id) => changeOptions({ maxSide: id === "original" ? null : Number(id) as 1600 | 2400 | 3200 })}
              options={MAX_SIDE_OPTIONS}
              theme={theme}
              value={maxSide}
              valueLabel={maxSideLabel}
              wrapLabel
            />
          </View>
          <View style={styles.selectItem}>
            <Text style={styles.label}>输出格式</Text>
            <Select
              disabled={handingOff}
              flex={0}
              label="输出格式"
              onChange={(id) => changeOptions({ format: id })}
              options={FORMAT_OPTIONS}
              theme={theme}
              value={options.format}
              valueLabel={formatLabel}
              wrapLabel
            />
          </View>
        </View>

        <Text style={textStyles.muted}>{IMAGE_EDIT_HELP}</Text>
        {preparing ? <Text accessibilityLiveRegion="polite" style={textStyles.muted}>正在处理 {progress.done} / {progress.total} 张…</Text> : null}
        {results && !changed ? <Text accessibilityLiveRegion="polite" style={textStyles.muted}>{IMAGE_EDIT_UNCHANGED}</Text> : null}
        {previewErrors.size > 0 ? <Text accessibilityRole="alert" style={textStyles.error}>预览无法显示。请重新生成预览后再上传。</Text> : null}
        {error ? <Text accessibilityRole="alert" style={textStyles.error}>{error}</Text> : null}
      </View>
    </View>

    <View style={styles.actions}>
      <View style={styles.actionItem}>
        <Button
          busy={kind === "generating" || kind === "uploading"}
          disabled={primaryBlocked}
          label={PRIMARY_LABEL[kind]}
          onPress={() => { if (kind === "upload") void handoff(); else void generate(); }}
        />
      </View>
      <View style={styles.actionItem}><Button tone="ghost" label="取消" onPress={onCancel} /></View>
    </View>
  </View>;
}

function createStyles(theme: Palette, wide: boolean) {
  return StyleSheet.create({
    panel: {
      borderColor: theme.divider,
      borderWidth: 1,
      borderRadius: radii.lg,
      backgroundColor: theme.bgSoft,
      gap: spacing.md,
      padding: spacing.md,
    },
    layout: {
      flexDirection: wide ? "row" : "column",
      alignItems: wide ? "flex-start" : "stretch",
      gap: spacing.lg,
    },
    column: {
      flex: wide ? 1 : undefined,
      minWidth: 0,
      gap: spacing.sm,
      width: wide ? undefined : "100%",
    },
    previewFrame: {
      alignItems: "center",
      backgroundColor: theme.bgDeep,
      borderColor: theme.divider,
      borderRadius: radii.md,
      borderWidth: 1,
      height: wide ? 320 : 240,
      justifyContent: "center",
      overflow: "hidden",
      padding: spacing.sm,
      width: "100%",
    },
    previewImage: { height: "100%", width: "100%" },
    previewOverlay: { position: "absolute" },
    placeholder: { paddingHorizontal: spacing.md, textAlign: "center" },
    pager: { alignItems: "center", flexDirection: "row", gap: spacing.md, justifyContent: "center" },
    position: { minWidth: 96, textAlign: "center" },
    iconSlot: { width: 44 },
    rotation: { alignItems: "center", flexDirection: "row", flexWrap: "wrap", gap: spacing.sm },
    selects: { flexDirection: "row", flexWrap: "wrap", gap: spacing.sm },
    selectItem: { flexBasis: 160, flexGrow: 1, gap: spacing.xs, minWidth: 0 },
    label: { color: theme.fg, fontSize: 14, lineHeight: 21, fontWeight: "500" },
    actions: {
      flexDirection: wide ? "row" : "column",
      flexWrap: "wrap",
      gap: spacing.sm,
    },
    actionItem: { flexBasis: wide ? 0 : "auto", flexGrow: 1 },
  });
}

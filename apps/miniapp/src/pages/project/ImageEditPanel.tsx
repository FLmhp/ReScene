import {
  DEFAULT_IMAGE_EDIT,
  IMAGE_EDIT_DIRTY,
  IMAGE_EDIT_HELP,
  IMAGE_EDIT_UNCHANGED,
  imageEditFormat,
  type ImageEditOptions,
} from "@rescene/uploader";
import { Button, Image, Picker, Text, View } from "@tarojs/components";
import { useEffect, useRef, useState } from "react";

import {
  prepareChosenImageEditBatch,
  releasePreparedImageEdit,
  type PreparedImageEdit,
} from "../../imageEdit";
import type { ChosenFile } from "../../upload";

const MAX_SIDE_OPTIONS = [
  { value: "original", label: "原尺寸" },
  { value: "1600", label: "1600 px" },
  { value: "2400", label: "2400 px" },
  { value: "3200", label: "3200 px" },
] as const;
type MaxSideChoice = (typeof MAX_SIDE_OPTIONS)[number]["value"];

const FORMAT_OPTIONS = [
  { value: "original", label: "保持原格式" },
  { value: "jpeg", label: "JPG" },
  { value: "png", label: "PNG" },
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

function messageOf(reason: unknown): string {
  return reason instanceof Error && reason.message ? reason.message : "无法生成预览";
}

/**
 * Inline editor for the current picker batch. The page owns lifecycle and the
 * queue handoff; this component owns the transient preview state and releases
 * every generated file when it goes away.
 */
export function ImageEditPanel({ files, isContextCurrent, onCancel, onStale, onHandoff }: {
  files: readonly ChosenFile[];
  isContextCurrent: () => boolean;
  onCancel: () => void;
  onStale: () => void;
  onHandoff: (results: readonly PreparedImageEdit[], isCurrent: () => boolean) => Promise<void>;
}) {
  const [options, setOptions] = useState<ImageEditOptions>({ ...DEFAULT_IMAGE_EDIT });
  const [results, setResults] = useState<PreparedImageEdit[] | null>(null);
  const [index, setIndex] = useState(0);
  const [progress, setProgress] = useState({ done: 0, total: files.length });
  const [preparing, setPreparing] = useState(false);
  const [handingOff, setHandingOff] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState("");
  const [previewErrors, setPreviewErrors] = useState<ReadonlySet<string>>(() => new Set());
  // Preview path whose <Image> reported onLoad; stale after paging or regenerating.
  const [loadedPath, setLoadedPath] = useState<string | null>(null);

  const resultsRef = useRef<PreparedImageEdit[] | null>(null);
  const mounted = useRef(true);
  const generation = useRef(0);
  const activeRun = useRef<Promise<unknown> | null>(null);
  const handoffPromise = useRef<Promise<void> | null>(null);
  const handoffLock = useRef(false);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      generation.current += 1;
      const run = activeRun.current;
      const handoff = handoffPromise.current;
      const prepared = resultsRef.current;
      resultsRef.current = null;
      // A Canvas export cannot be interrupted. Release its finished files only
      // after the in-flight batch and handoff have settled.
      void (async () => {
        if (run) await run.catch(() => undefined);
        if (handoff) await handoff.catch(() => undefined);
        for (const result of prepared ?? []) releasePreparedImageEdit(result);
      })();
    };
  }, []);

  function releaseResults(): void {
    const old = resultsRef.current;
    resultsRef.current = null;
    if (old) for (const result of old) releasePreparedImageEdit(result);
  }

  function invalidateResults(): void {
    generation.current += 1;
    setResults(null);
    setLoadedPath(null);
    setPreviewErrors(new Set());
    releaseResults();
  }

  function goTo(next: number): void {
    if (handingOff) return;
    setLoadedPath(null);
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
    const snapshot: ImageEditOptions = { ...options };
    const isCurrent = () => mounted.current && generation.current === run;
    setPreparing(true);
    setDirty(false);
    setError("");
    setPreviewErrors(new Set());
    setLoadedPath(null);
    setIndex(0);
    setProgress({ done: 0, total: files.length });
    setResults(null);
    releaseResults();

    const task = prepareChosenImageEditBatch(files, snapshot, isCurrent, (done, total) => {
      if (isCurrent()) setProgress({ done, total });
    });
    activeRun.current = task;
    try {
      const prepared = await task;
      if (!prepared) return;
      if (!mounted.current) {
        for (const result of prepared) releasePreparedImageEdit(result);
        return;
      }
      if (!isContextCurrent()) {
        for (const result of prepared) releasePreparedImageEdit(result);
        onStale();
        return;
      }
      if (generation.current !== run) {
        for (const result of prepared) releasePreparedImageEdit(result);
        return;
      }
      resultsRef.current = prepared;
      setResults(prepared);
    } catch (failure) {
      if (isCurrent()) setError(messageOf(failure));
    } finally {
      if (activeRun.current === task) activeRun.current = null;
      if (mounted.current) setPreparing(false);
    }
  }

  async function handoff(): Promise<void> {
    const prepared = resultsRef.current;
    if (!prepared || !prepared.some((result) => result.plan.changed)
      || preparing || handoffLock.current || previewErrors.size > 0) return;
    if (loadedPath === null || prepared[index]?.previewPath !== loadedPath) return;
    if (!isContextCurrent()) { onStale(); return; }
    handoffLock.current = true;
    const run = generation.current;
    const isCurrent = () => mounted.current
      && generation.current === run
      && resultsRef.current === prepared
      && isContextCurrent();
    setHandingOff(true);
    setError("");
    let task: Promise<void>;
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
      await task;
    } catch (failure) {
      if (isCurrent()) setError(messageOf(failure));
    } finally {
      handoffLock.current = false;
      if (handoffPromise.current === task) handoffPromise.current = null;
      if (mounted.current) setHandingOff(false);
    }
  }

  const current = results?.[index] ?? null;
  const currentFailed = current ? previewErrors.has(current.previewPath) : false;
  const changed = results?.some((result) => result.plan.changed) ?? false;
  const total = results?.length ?? 0;
  let kind: PrimaryKind;
  if (handingOff) kind = "uploading";
  else if (preparing) kind = "generating";
  else if (!results) kind = error ? "retry" : "generate";
  else if (previewErrors.size > 0) kind = "regenerate";
  else if (!current || loadedPath !== current.previewPath) kind = "waiting";
  else kind = "upload";
  const primaryBlocked = kind === "generating" || kind === "waiting" || kind === "uploading" || (kind === "upload" && !changed);
  const angle = `${(options.quarterTurns * 90) % 360}°`;
  const maxSide: MaxSideChoice = options.maxSide === null ? "original" : String(options.maxSide) as MaxSideChoice;
  const maxSideIndex = Math.max(0, MAX_SIDE_OPTIONS.findIndex((option) => option.value === maxSide));
  const formatIndex = Math.max(0, FORMAT_OPTIONS.findIndex((option) => option.value === options.format));
  const maxSideLabel = MAX_SIDE_OPTIONS[maxSideIndex]?.label ?? "";
  const formatLabel = FORMAT_OPTIONS[formatIndex]?.label ?? "";
  const placeholder = dirty ? IMAGE_EDIT_DIRTY
    : preparing ? "正在生成预览…"
      : error ? "预览生成失败"
        : "生成预览后可在此查看结果。";

  return <View className="card image-edit-panel" aria-label="编辑后上传图片">
    <View className="image-edit-heading">
      <Text className="section-heading">编辑后上传图片</Text>
      <Text className="muted">选中的 {files.length} 张图片将按同一组设置处理。</Text>
    </View>

    <View className="image-edit-layout">
      <View className="image-edit-column">
        <View className="image-edit-preview-frame">
          {current ? <>
            <Image
              key={current.previewPath}
              className="image-edit-preview-image"
              src={current.previewPath}
              mode="aspectFit"
              style={{ opacity: currentFailed ? 0 : 1 }}
              aria-label={`预览 ${current.plan.name}`}
              onError={() => {
                if (resultsRef.current !== results) return;
                setLoadedPath(null);
                setPreviewErrors((errors) => new Set(errors).add(current.previewPath));
              }}
              onLoad={() => {
                if (resultsRef.current !== results) return;
                setLoadedPath(current.previewPath);
                setPreviewErrors((errors) => {
                  if (!errors.has(current.previewPath)) return errors;
                  const next = new Set(errors);
                  next.delete(current.previewPath);
                  return next;
                });
              }}
            />
            {currentFailed ? <Text className="error image-edit-preview-overlay" aria-live="assertive">预览无法显示</Text> : null}
          </> : <Text className="muted image-edit-preview-placeholder" aria-live="polite">{placeholder}</Text>}
        </View>

        {current ? <View className="image-edit-meta" aria-live="polite">
          <Text className="image-edit-name">{current.plan.name}</Text>
          {total < 2 ? <Text className="muted">第 {index + 1} / {total} 张</Text> : null}
          <Text className="muted">原 {current.source.width} × {current.source.height} · {imageEditFormat(current.source.mimeType)}</Text>
          <Text className="muted">结果 {current.plan.width} × {current.plan.height} · {imageEditFormat(current.plan.mimeType)}</Text>
          {!current.plan.changed ? <Text className="muted">无需处理</Text> : null}
        </View> : null}

        {results && total >= 2 ? <View className="image-edit-nav">
          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost image-edit-icon"
            aria-label="上一张" disabled={index <= 0 || handingOff} onClick={() => goTo(Math.max(0, index - 1))}><Text aria-hidden>‹</Text></Button>
          <Text className="muted image-edit-position" aria-live="polite">第 {index + 1} / {total} 张</Text>
          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost image-edit-icon"
            aria-label="下一张" disabled={index >= total - 1 || handingOff} onClick={() => goTo(Math.min(total - 1, index + 1))}><Text aria-hidden>›</Text></Button>
        </View> : null}
      </View>

      <View className="image-edit-column">
        <View className="image-edit-rotation">
          <Text className="label">旋转</Text>
          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost image-edit-icon"
            aria-label="向左旋转 90°" disabled={handingOff} onClick={() => rotate(-1)}><Text aria-hidden>↶</Text></Button>
          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost image-edit-icon"
            aria-label="向右旋转 90°" disabled={handingOff} onClick={() => rotate(1)}><Text aria-hidden>↷</Text></Button>
          <Text className="muted" aria-live="polite">旋转角度：{angle}</Text>
        </View>

        <View className="image-edit-selects">
          <View className="image-edit-field">
            <Text className="label">最长边</Text>
            <Picker mode="selector" range={MAX_SIDE_OPTIONS.map((option) => option.label)} value={maxSideIndex} disabled={handingOff}
              onChange={(event) => {
                const option = MAX_SIDE_OPTIONS[Number(event.detail.value)];
                if (option) changeOptions({ maxSide: option.value === "original" ? null : Number(option.value) as 1600 | 2400 | 3200 });
              }}>
              <View className="image-edit-picker" aria-label={`最长边：${maxSideLabel}`}>{maxSideLabel} ▾</View>
            </Picker>
          </View>
          <View className="image-edit-field">
            <Text className="label">输出格式</Text>
            <Picker mode="selector" range={FORMAT_OPTIONS.map((option) => option.label)} value={formatIndex} disabled={handingOff}
              onChange={(event) => {
                const option = FORMAT_OPTIONS[Number(event.detail.value)];
                if (option) changeOptions({ format: option.value });
              }}>
              <View className="image-edit-picker" aria-label={`输出格式：${formatLabel}`}>{formatLabel} ▾</View>
            </Picker>
          </View>
        </View>

        <Text className="muted">{IMAGE_EDIT_HELP}</Text>
        {preparing ? <Text className="muted" aria-live="polite">正在处理 {progress.done} / {progress.total} 张…</Text> : null}
        {results && !changed ? <Text className="muted" aria-live="polite">{IMAGE_EDIT_UNCHANGED}</Text> : null}
        {previewErrors.size > 0 ? <Text className="error" aria-live="assertive">预览无法显示。请重新生成预览后再上传。</Text> : null}
        {error ? <Text className="error" aria-live="assertive">{error}</Text> : null}
      </View>
    </View>

    <View className="image-edit-actions">
      <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button"
        disabled={primaryBlocked} onClick={() => { if (kind === "upload") void handoff(); else void generate(); }}>{PRIMARY_LABEL[kind]}</Button>
      <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost"
        disabled={handingOff} onClick={onCancel}>取消</Button>
    </View>
  </View>;
}

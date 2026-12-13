import {
  DEFAULT_IMAGE_EDIT,
  IMAGE_EDIT_DIRTY,
  IMAGE_EDIT_HELP,
  IMAGE_EDIT_UNCHANGED,
  imageEditFormat,
  type ImageEditOptions,
} from "@rescene/uploader";
import { useEffect, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";

import { drawImageEditPreview, prepareImageEditFiles, type PreparedImageEdit } from "./imageEditBrowser";

export type ImageEditOutcome = "queued" | "cancelled" | "failed";
export type ImageEditHandoff = (files: File[], isCurrent: () => boolean) => Promise<ImageEditOutcome>;

type ImageEditPanelProps = {
  files: readonly File[];
  onCancel: () => void;
  onHandoff: ImageEditHandoff;
};

type QuarterTurns = ImageEditOptions["quarterTurns"];
type MaxSide = ImageEditOptions["maxSide"];
type OutputFormat = ImageEditOptions["format"];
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
  return error instanceof Error ? error.message : "无法生成预览";
}

export function ImageEditPanel({ files, onCancel, onHandoff }: ImageEditPanelProps) {
  const [options, setOptions] = useState<ImageEditOptions>({ ...DEFAULT_IMAGE_EDIT });
  const [results, setResults] = useState<PreparedImageEdit[] | null>(null);
  const [index, setIndex] = useState(0);
  const [progress, setProgress] = useState({ done: 0, total: files.length });
  const [preparing, setPreparing] = useState(false);
  const [handingOff, setHandingOff] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState("");
  const [previewed, setPreviewed] = useState<PreparedImageEdit | null>(null);
  const [previewFailed, setPreviewFailed] = useState(false);
  const mounted = useRef(true);
  const generation = useRef(0);
  const activeRun = useRef<number | null>(null);
  const handoffLock = useRef(false);
  const previewRequest = useRef(0);
  // The action a keyboard press started on; a press must not complete a different action
  // that the primary button turned into while the key was still held.
  const armedAction = useRef<PrimaryKind | null>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    mounted.current = true;
    headingRef.current?.focus();
    return () => {
      mounted.current = false;
      generation.current += 1;
      previewRequest.current += 1;
    };
  }, []);

  useEffect(() => {
    const result = results?.[index];
    const canvas = canvasRef.current;
    if (!result || !canvas) return;
    const request = ++previewRequest.current;
    const current = () => mounted.current && previewRequest.current === request;
    // Reset the backing store so the previous page's pixels never masquerade as the new result.
    canvas.width = 0;
    canvas.height = 0;
    setPreviewed(null);
    setPreviewFailed(false);
    void drawImageEditPreview(result, canvas, current).then((drawn) => {
      if (drawn && current()) setPreviewed(result);
    }, (failure: unknown) => {
      if (!current()) return;
      setPreviewFailed(true);
      setError(`${result.source.name}：${messageOf(failure)}`);
    });
    return () => { previewRequest.current += 1; };
  }, [index, results]);

  function invalidateOldResults(): void {
    generation.current += 1;
    previewRequest.current += 1;
    setResults(null);
    setPreviewed(null);
    setPreviewFailed(false);
    setError("");
    if (canvasRef.current) {
      canvasRef.current.width = 0;
      canvasRef.current.height = 0;
    }
  }

  function changeOptions(patch: Partial<ImageEditOptions>): void {
    const differs = (Object.keys(patch) as (keyof ImageEditOptions)[]).some((key) => patch[key] !== options[key]);
    if (!differs) return;
    const invalidating = results !== null || activeRun.current !== null;
    setOptions((current) => ({ ...current, ...patch }));
    invalidateOldResults();
    if (invalidating) setDirty(true);
  }

  function rotate(delta: 1 | -1): void {
    const invalidating = results !== null || activeRun.current !== null;
    setOptions((current) => ({
      ...current,
      quarterTurns: ((current.quarterTurns + delta + 4) % 4) as QuarterTurns,
    }));
    invalidateOldResults();
    if (invalidating) setDirty(true);
  }

  async function generate(): Promise<void> {
    if (activeRun.current !== null) return;
    const run = ++generation.current;
    const snapshot: ImageEditOptions = { ...options };
    activeRun.current = run;
    previewRequest.current += 1;
    setPreparing(true);
    setDirty(false);
    setError("");
    setPreviewed(null);
    setPreviewFailed(false);
    setResults(null);
    setIndex(0);
    setProgress({ done: 0, total: files.length });
    try {
      const prepared = await prepareImageEditFiles(
        files,
        snapshot,
        () => mounted.current && generation.current === run,
        (done, total) => {
          if (mounted.current && generation.current === run) setProgress({ done, total });
        },
      );
      if (!mounted.current || generation.current !== run) return;
      if (!prepared) throw new Error("无法生成预览");
      setResults(prepared);
    } catch (failure) {
      if (mounted.current && generation.current === run) setError(messageOf(failure));
    } finally {
      if (activeRun.current === run) {
        activeRun.current = null;
        if (mounted.current) setPreparing(false);
      }
    }
  }

  async function handoff(): Promise<void> {
    if (!results || previewed !== results[index] || !results.some((result) => result.plan.changed) || handoffLock.current) return;
    handoffLock.current = true;
    const run = generation.current;
    const batch = results.map((result) => result.file);
    setHandingOff(true);
    setError("");
    try {
      const outcome = await onHandoff(batch, () => mounted.current && generation.current === run);
      if (outcome === "failed" && mounted.current && generation.current === run) setError("未能开始上传，请重试");
    } catch (failure) {
      if (mounted.current && generation.current === run) setError(messageOf(failure));
    } finally {
      handoffLock.current = false;
      if (mounted.current) setHandingOff(false);
    }
  }

  const angle = `${(options.quarterTurns * 90) % 360}°`;
  const changed = results?.some((result) => result.plan.changed) ?? false;
  const current = results?.[index] ?? null;
  const total = results?.length ?? 0;

  let kind: PrimaryKind;
  if (handingOff) kind = "uploading";
  else if (preparing) kind = "generating";
  else if (!results) kind = error ? "retry" : "generate";
  else if (previewFailed) kind = "regenerate";
  else if (previewed !== current) kind = "waiting";
  else kind = "upload";
  const primaryInactive = kind === "generating" || kind === "waiting" || kind === "uploading" || (kind === "upload" && !changed);

  function onPrimaryKeyDown(event: KeyboardEvent<HTMLButtonElement>): void {
    if (event.key !== "Enter" && event.key !== " ") return;
    if (event.repeat) {
      event.preventDefault();
      return;
    }
    armedAction.current = kind;
  }

  function onPrimaryClick(event: MouseEvent<HTMLButtonElement>): void {
    const armed = armedAction.current;
    armedAction.current = null;
    if (primaryInactive) return;
    if (armed !== null && armed !== kind) return;
    if (kind === "upload") {
      // The second click of a double-click must not confirm what the first click only revealed.
      if (event.detail > 1) return;
      void handoff();
      return;
    }
    void generate();
  }

  return (
    <section className="image-edit-panel" aria-label="编辑后上传图片" aria-labelledby="image-edit-title">
      <header className="image-edit-header">
        <div>
          <h2 id="image-edit-title" ref={headingRef} tabIndex={-1}>编辑后上传图片</h2>
          <p className="image-edit-subtitle">选中的 {files.length} 张图片将按同一组设置处理。</p>
        </div>
      </header>

      <div className="image-edit-layout">
        <div className="image-edit-preview">
          <div className="image-edit-frame">
            {current ? (
              <canvas ref={canvasRef} role="img" aria-label="图片预览" />
            ) : (
              <p className={dirty ? "image-edit-status" : "image-edit-placeholder"} role="status">
                {dirty ? IMAGE_EDIT_DIRTY : preparing ? "正在生成预览…" : error ? "预览生成失败" : "生成预览后可在此查看结果。"}
              </p>
            )}
          </div>
          {results && current ? (
            <div className="image-edit-meta" aria-live="polite">
              <p className="image-edit-name">{current.plan.name}</p>
              {total < 2 && <p className="image-edit-dimensions">第 {index + 1} / {total} 张</p>}
              <p className="image-edit-dimensions" data-testid="image-edit-dimensions">
                原 {current.source.width} × {current.source.height} · {imageEditFormat(current.source.mimeType)}；结果 {current.plan.width} × {current.plan.height} · {imageEditFormat(current.plan.mimeType)}
              </p>
              {!current.plan.changed && <span className="image-edit-badge">无需处理</span>}
            </div>
          ) : null}
          {results && total >= 2 ? (
            <div className="image-edit-navigation">
              <button
                type="button"
                className="image-edit-icon"
                aria-label="上一张"
                title="上一张"
                aria-disabled={index <= 0 || handingOff}
                onClick={() => { if (index > 0 && !handingOff) setIndex(index - 1); }}
              ><span aria-hidden="true">‹</span></button>
              <span className="image-edit-position">第 {index + 1} / {total} 张</span>
              <button
                type="button"
                className="image-edit-icon"
                aria-label="下一张"
                title="下一张"
                aria-disabled={index >= total - 1 || handingOff}
                onClick={() => { if (index < total - 1 && !handingOff) setIndex(index + 1); }}
              ><span aria-hidden="true">›</span></button>
            </div>
          ) : null}
        </div>

        <div className="image-edit-settings">
          <div className="image-edit-rotation" role="group" aria-label="旋转">
            <span className="image-edit-label">旋转</span>
            <button type="button" className="image-edit-icon" aria-label="向左旋转 90°" title="向左旋转 90°" disabled={handingOff} onClick={() => rotate(-1)}><span aria-hidden="true">↶</span></button>
            <button type="button" className="image-edit-icon" aria-label="向右旋转 90°" title="向右旋转 90°" disabled={handingOff} onClick={() => rotate(1)}><span aria-hidden="true">↷</span></button>
            <span className="image-edit-angle">旋转角度：<output>{angle}</output></span>
          </div>

          <div className="image-edit-fields">
            <div className="image-edit-field">
              <label htmlFor="image-edit-max-side">最长边</label>
              <select
                id="image-edit-max-side"
                value={options.maxSide === null ? "" : String(options.maxSide)}
                disabled={handingOff}
                onChange={(event) => {
                  const value = event.currentTarget.value;
                  changeOptions({ maxSide: value === "" ? null : Number(value) as Exclude<MaxSide, null> });
                }}
              >
                <option value="">原尺寸</option>
                <option value="1600">1600 px</option>
                <option value="2400">2400 px</option>
                <option value="3200">3200 px</option>
              </select>
            </div>
            <div className="image-edit-field">
              <label htmlFor="image-edit-format">输出格式</label>
              <select
                id="image-edit-format"
                value={options.format}
                disabled={handingOff}
                onChange={(event) => changeOptions({ format: event.currentTarget.value as OutputFormat })}
              >
                <option value="original">保持原格式</option>
                <option value="jpeg">JPG</option>
                <option value="png">PNG</option>
              </select>
            </div>
          </div>

          <p className="image-edit-help">{IMAGE_EDIT_HELP}</p>
          {preparing && <p className="image-edit-status" role="status">正在处理 {Math.min(progress.done + 1, progress.total)} / {progress.total} 张…</p>}
          {results && !changed && !previewFailed && <p className="image-edit-status" role="status">{IMAGE_EDIT_UNCHANGED}</p>}
          {error && <div className="image-edit-error" role="alert"><p>{error}</p></div>}
        </div>
      </div>

      <div className="image-edit-actions">
        <button
          type="button"
          className="image-edit-primary"
          aria-disabled={primaryInactive}
          onKeyDown={onPrimaryKeyDown}
          onBlur={() => { armedAction.current = null; }}
          onClick={onPrimaryClick}
        >
          {PRIMARY_LABEL[kind]}
        </button>
        <button type="button" onClick={onCancel}>取消</button>
      </div>
    </section>
  );
}

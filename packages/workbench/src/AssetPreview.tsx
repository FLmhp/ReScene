"use client";

import type { ResceneClient } from "@rescene/api-client";
import { useCallback, useEffect, useRef, useState } from "react";

import { previewUrl } from "./previewBatch";

const RETRY_DELAYS = [0, 600, 1800];

export function AssetPreview({ client, id, filename, ready }: { client: ResceneClient; id: string; filename: string; ready: boolean }) {
  const host = useRef<HTMLDivElement>(null);
  const timer = useRef<number | null>(null);
  const retryRef = useRef<() => void>(() => {});
  const [visible, setVisible] = useState(false);
  const [url, setUrl] = useState("");
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [retries, setRetries] = useState(0);
  const image = /\.(jpg|jpeg|png)$/i.test(filename);
  useEffect(() => {
    if (!host.current || typeof IntersectionObserver === "undefined") { setVisible(true); return; }
    const observer = new IntersectionObserver(([entry]) => {
      if (entry?.isIntersecting) { setVisible(true); observer.disconnect(); }
    }, { rootMargin: "120px" });
    observer.observe(host.current);
    return () => observer.disconnect();
  }, []);
  useEffect(() => () => window.clearTimeout(timer.current ?? undefined), []);
  const retry = useCallback(() => {
    setUrl("");
    if (retries >= RETRY_DELAYS.length) { setFailed(true); return; }
    setRetries(retries + 1);
    window.clearTimeout(timer.current ?? undefined);
    timer.current = window.setTimeout(() => setAttempt((value) => value + 1), RETRY_DELAYS[retries]);
  }, [retries]);
  useEffect(() => { retryRef.current = retry; }, [retry]);
  useEffect(() => {
    if (!visible || !ready || !image) return;
    let active = true;
    setFailed(false);
    void previewUrl(client, id).then((value) => { if (active) setUrl(value); }).catch(() => { if (active) retryRef.current(); });
    return () => { active = false; };
  }, [client, id, ready, image, visible, attempt]);
  return <div className="asset-preview" ref={host}>
    {url && !failed ? <img loading="lazy" src={url} alt={filename} onError={() => retryRef.current()} /> :
      failed ? <button type="button" aria-label={`重试预览 ${filename}`} onClick={() => { setRetries(0); setFailed(false); setAttempt((value) => value + 1); }}>重试预览</button> :
      <span aria-hidden="true">{image ? "图片" : "视频"}</span>}
  </div>;
}

import type { Asset } from "@rescene/schemas";
import { Button, Image, Text, View } from "@tarojs/components";
import Taro from "@tarojs/taro";
import { useEffect, useState } from "react";
import { client } from "./api";

let thumbnailSequence = 0;

export function AssetThumbnail({ asset }: { asset: Asset }) {
  // The id is the observer target; it must be unique per page, not derived
  // from the asset (ids may start with a digit or contain characters a
  // selector treats specially).
  const [thumbnailId] = useState(() => `asset-thumb-${++thumbnailSequence}`);
  const [preview, setPreview] = useState<{ assetId: string; url: string } | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [nearViewport, setNearViewport] = useState(false);
  const eligible = asset.status === "READY" && /\.(png|jpe?g)$/i.test(asset.filename);
  // `<Image lazyLoad>` only defers rendering; the signed URL must not be
  // requested until the tile is close to the viewport.
  useEffect(() => {
    if (!eligible) return;
    let active = true;
    let stop: (() => void) | undefined;
    const reveal = () => {
      if (!active) return;
      setNearViewport(true);
      stop?.();
    };
    try {
      if (typeof Taro.createIntersectionObserver !== "function") { reveal(); return; }
      const page = Taro.getCurrentInstance().page;
      if (!page) { reveal(); return; }
      const observer = Taro.createIntersectionObserver(page, { thresholds: [0] });
      stop = () => { try { observer.disconnect(); } catch { /* The observer is already gone. */ } };
      observer.relativeToViewport({ bottom: 200 }).observe(`#${thumbnailId}`, (result) => {
        if (result.errMsg) { reveal(); return; }
        if ((result.intersectionRatio ?? 0) > 0 || (result.intersectionRect?.height ?? 0) > 0) reveal();
      });
    } catch { reveal(); }
    return () => { active = false; stop?.(); };
  }, [eligible, thumbnailId]);
  useEffect(() => {
    if (!eligible || !nearViewport) return;
    let active = true;
    setFailed(false);
    void client.getAssetPreview(asset.id).then((value) => { if (active) setPreview({ assetId: asset.id, url: value.url }); }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [asset.id, eligible, nearViewport, attempt]);
  if (eligible && preview?.assetId === asset.id && !failed) return <Image className="preview-image" src={preview.url} lazyLoad mode="aspectFill" onError={() => setFailed(true)} />;
  return <View id={thumbnailId} className="preview-image preview-placeholder">
    {failed ? <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact" onClick={() => { setPreview(null); setAttempt((value) => value + 1); }}>重试预览</Button> : <Text>{eligible ? "图片" : "文件"}</Text>}
  </View>;
}

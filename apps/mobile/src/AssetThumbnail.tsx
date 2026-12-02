import { useEffect, useState } from "react";
import { Image, Pressable } from "react-native";
import { ScaledText as Text } from "./ui";
import type { Asset } from "@rescene/schemas";
import { cachedAssetPreview, forgetAssetPreview, loadAssetPreview } from "./api";
import { useAppearance } from "./appearance";

export function AssetThumbnail({ asset, fill = false }: { asset: Asset; fill?: boolean }) {
  const { theme } = useAppearance();
  const [url, setUrl] = useState(() => cachedAssetPreview(asset.id) ?? "");
  const [attempt, setAttempt] = useState(0);
  const [failed, setFailed] = useState(false);
  const eligible = asset.status === "READY" && /\.(jpg|png|jpeg)$/i.test(asset.filename);
  useEffect(() => {
    if (!eligible) return;
    const cached = cachedAssetPreview(asset.id);
    if (cached) {
      setUrl(cached);
      setFailed(false);
      return;
    }
    let active = true;
    setFailed(false);
    void loadAssetPreview(asset.id).then((value) => {
      if (active) setUrl(value);
    }).catch(() => {
      if (active) setFailed(true);
    });
    return () => { active = false; };
  }, [asset.id, eligible, attempt]);
  function retry() {
    forgetAssetPreview(asset.id);
    setUrl("");
    setAttempt((value) => value + 1);
  }
  return <Pressable disabled={!failed} accessibilityRole={failed ? "button" : undefined} accessibilityLabel={failed ? `重试预览 ${asset.filename}` : undefined} onPress={retry} style={{ width: "100%", ...(fill ? { height: "100%" } : { aspectRatio: 4 / 3 }), overflow: "hidden", backgroundColor: theme.bgDeep, alignItems: "center", justifyContent: "center" }}>
    {url && !failed ? <Image accessibilityLabel={asset.filename} source={{ uri: url }} resizeMode="cover" style={{ width: "100%", height: "100%" }} onError={() => { forgetAssetPreview(asset.id); setFailed(true); }} /> :
      <Text style={{ color: theme.muted, fontSize: 12, lineHeight: 16 }}>{failed ? "重试预览" : eligible ? "图片" : "文件"}</Text>}
  </Pressable>;
}

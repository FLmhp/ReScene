import { useCallback, useEffect, useRef, useState, type ComponentType, type RefAttributes } from "react";
import { ActivityIndicator, Pressable, View } from "react-native";
import {
  WebView as WebViewBase,
  type WebViewMessageEvent,
  type WebViewProps,
} from "react-native-webview";

import { client, webBaseUrl } from "../api";
import { useAppearance } from "../appearance";
import { spacing } from "../theme";
import { Button, ScaledText as Text } from "../ui";

/** The viewer canvas is fixed dark in every palette; its chrome keeps its own contrast. */
const CANVAS_TEXT = "#F1F5F9";
const CANVAS_MUTED = "#94A3B8";
const CANVAS_DANGER = "#FCA5A5";

type WebViewHandle = { injectJavaScript: (script: string) => void };

/**
 * react-native-webview 14 declares the root component as
 * `Component<WebViewProps & undefined>`, so React 19 typings collapse its
 * props to `never`. The runtime component accepts WebViewProps; re-type the
 * same component instead of widening props to `any`.
 */
const WebView = WebViewBase as unknown as ComponentType<WebViewProps & RefAttributes<WebViewHandle>>;

export function ViewerScreen({ reconstructionId, onBack, backLabel = "返回任务" }: { reconstructionId: string; onBack: () => void; backLabel?: string }) {
  const { theme, dark } = useAppearance();
  const webview = useRef<WebViewHandle>(null);
  const [error, setError] = useState("");
  const [immersive, setImmersive] = useState(false);
  const [viewer, setViewer] = useState<{ url: string; generation: number; scene: string } | null>(null);
  const generation = useRef(0);
  const scene = JSON.stringify([reconstructionId, dark]);
  const currentScene = useRef(scene);
  currentScene.current = scene;
  const trustedOrigin = new URL(webBaseUrl).origin;

  const load = useCallback(() => {
    const nextGeneration = ++generation.current;
    setError("");
    setImmersive(false);
    setViewer({
      url: `${webBaseUrl}/viewer?reconstruction=${encodeURIComponent(reconstructionId)}&theme=${dark ? "dark" : "light"}`,
      generation: nextGeneration,
      scene,
    });
  }, [reconstructionId, dark, scene]);

  useEffect(() => {
    load();
    return () => { generation.current += 1; };
  }, [load]);

  function isCurrent(instance: NonNullable<typeof viewer>) {
    return generation.current === instance.generation && currentScene.current === instance.scene;
  }

  function isViewerDocument(url: string) {
    try {
      const document = new URL(url);
      return document.origin === trustedOrigin && document.pathname.replace(/\/$/, "") === "/viewer";
    } catch { return false; }
  }

  async function receive(event: WebViewMessageEvent, instance: NonNullable<typeof viewer>) {
    try {
      if (!isCurrent(instance)) return;
      // Android's WebMessageListener supplies the source origin, not a document URL.
      // Legacy WebViews can supply the full URL or omit it; navigation pins the viewer document.
      const pageUrl = event.nativeEvent.url;
      if (pageUrl && pageUrl !== trustedOrigin && !isViewerDocument(pageUrl)) return;
      const request: unknown = JSON.parse(event.nativeEvent.data);
      if (!request || typeof request !== "object") return;
      const payload = request as Record<string, unknown>;
      if (payload.type === "RESCENE_VIEWER_FULLSCREEN") {
        if (typeof payload.active === "boolean") setImmersive(payload.active);
        return;
      }
      if (payload.type !== "RESCENE_MANIFEST_REQUEST" || payload.reconstructionId !== reconstructionId || typeof payload.requestId !== "string") return;
      let response: Record<string, string>;
      try {
        const manifest = await client.getManifest(reconstructionId);
        const artifact = manifest.artifacts.find((item) => item.kind === "spz") ?? manifest.artifacts.find((item) => item.kind === "ply");
        if (!artifact) throw new Error("没有可显示的 SPZ 或 PLY 产物");
        response = { type: "RESCENE_MANIFEST_RESPONSE", requestId: payload.requestId, src: artifact.url };
      } catch (reason) {
        response = { type: "RESCENE_MANIFEST_RESPONSE", requestId: payload.requestId, error: reason instanceof Error ? reason.message : "获取产物失败" };
      }
      if (!isCurrent(instance)) return;
      const data = JSON.stringify(JSON.stringify(response)).replace(/</g, "\\u003c");
      webview.current?.injectJavaScript(`window.dispatchEvent(new MessageEvent('message',{data:${data}})); true;`);
    } catch {
      // Ignore malformed messages from the page, never expose credentials.
    }
  }

  return <View style={{ flex: 1, backgroundColor: theme.canvas }}>
    {!immersive ? <View style={{
      flexDirection: "row",
      alignItems: "center",
      gap: spacing.sm,
      minHeight: 56,
      paddingHorizontal: spacing.lg,
      backgroundColor: theme.panel,
      borderBottomWidth: 1,
      borderBottomColor: theme.divider,
    }}>
      <Pressable accessibilityRole="button" accessibilityLabel={backLabel} hitSlop={8} onPress={onBack} style={{ minHeight: 44, minWidth: 44, flexDirection: "row", alignItems: "center", gap: 6 }}>
        <Text aria-hidden style={{ color: theme.accent, fontSize: 18, lineHeight: 22 }}>‹</Text>
        <Text style={{ color: theme.accent, fontSize: 16, lineHeight: 22, fontWeight: "600" }}>{backLabel}</Text>
      </Pressable>
      <Text accessibilityRole="header" numberOfLines={1} style={{ flex: 1, color: theme.fg, fontSize: 16, lineHeight: 22, fontWeight: "600", textAlign: "center" }}>三维场景</Text>
      <View style={{ width: 44, flexShrink: 0 }} />
    </View> : null}
    {viewer && viewer.scene === scene && !error ? <WebView
      key={viewer.generation}
      ref={webview}
      allowsInlineMediaPlayback
      javaScriptEnabled
      mixedContentMode="never"
      originWhitelist={[trustedOrigin]}
      onShouldStartLoadWithRequest={({ url }) => isViewerDocument(url)}
      onMessage={(event) => void receive(event, viewer)}
      onError={(event) => {
        if (isCurrent(viewer) && isViewerDocument(event.nativeEvent.url)) {
          generation.current += 1;
          setError("Viewer 加载失败，请检查网络后重试");
        }
      }}
      onHttpError={(event) => {
        if (isCurrent(viewer) && isViewerDocument(event.nativeEvent.url)) {
          generation.current += 1;
          setError(`Viewer 加载失败 (${event.nativeEvent.statusCode})`);
        }
      }}
      renderLoading={() => <View style={{ flex: 1, justifyContent: "center", alignItems: "center", gap: spacing.md, backgroundColor: theme.canvas }}><ActivityIndicator accessibilityLabel="正在加载三维场景" color={CANVAS_TEXT} /><Text style={{ color: CANVAS_MUTED, fontSize: 13, lineHeight: 18 }}>正在加载三维场景…</Text></View>}
      startInLoadingState
      source={{ uri: viewer.url }}
      style={{ flex: 1, backgroundColor: theme.canvas }}
    /> : <View style={{ flex: 1, justifyContent: "center", alignItems: "center", gap: spacing.md, padding: spacing.xl }}>
      {error ? <>
        <Text accessibilityRole="alert" style={{ color: CANVAS_DANGER, fontSize: 13, lineHeight: 18 }}>{error}</Text>
        <Button label="重试 Viewer" onPress={load} />
      </> : <><ActivityIndicator accessibilityLabel="正在获取三维场景" color={CANVAS_TEXT} /><Text style={{ color: CANVAS_MUTED, fontSize: 13, lineHeight: 18 }}>正在获取三维场景…</Text></>}
    </View>}
  </View>;
}

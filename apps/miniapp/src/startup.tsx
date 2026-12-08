import { Button, Image, Text, View } from "@tarojs/components";
import Taro, { useDidHide } from "@tarojs/taro";
import { useEffect, useState } from "react";

const LOGO_SRC = "/assets/rescene-mark.svg";

// A cold launch belongs to this JS instance only. The first page that asks
// consumes it, even when that page has nothing to wait for.
let launchConsumed = false;

function routePath(value: string | undefined): string {
  return (value ?? "").split(/[?#]/, 1)[0].replace(/^\/+/, "");
}

function currentRoute(): string {
  try {
    const router = Taro.getCurrentInstance().router as { path?: string } | undefined;
    if (router?.path) return routePath(router.path);
    const pages = Taro.getCurrentPages() as { route?: string }[];
    return routePath(pages[pages.length - 1]?.route);
  } catch {
    return "";
  }
}

export function useLaunchStartup(pending: boolean): boolean {
  const [qualified] = useState(() => {
    if (launchConsumed) return false;
    launchConsumed = true;
    let launch = "";
    try {
      launch = routePath(Taro.getLaunchOptionsSync().path);
    } catch {
      // Without launch options this is not a known cold route.
    }
    return Boolean(launch) && launch === currentRoute();
  });
  const [dismissed, setDismissed] = useState(!pending);
  useEffect(() => {
    if (!pending) setDismissed(true);
  }, [pending]);
  useDidHide(() => {
    setDismissed(true);
  });
  return qualified && pending && !dismissed;
}

/** Static-final-frame logo screen; wrap it in `Screen` for palette and safe area. */
export function StartupSplash({ onBack }: { onBack?: () => void } = {}) {
  return (
    <View className="startup-splash">
      <View className="startup-stage" role="status">
        <View className="startup-mark" aria-hidden>
          <View className="startup-corner startup-corner-top-left" />
          <View className="startup-corner startup-corner-top-right" />
          <View className="startup-corner startup-corner-bottom-right" />
          <View className="startup-corner startup-corner-bottom-left" />
          <View className="startup-logo">
            <Image className="startup-logo-image" src={LOGO_SRC} mode="aspectFit" />
          </View>
          <View className="startup-scan" />
        </View>
        <Text className="startup-text">正在启动 ReScene…</Text>
      </View>
      {onBack ? <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" onClick={onBack}>返回首页</Button> : null}
    </View>
  );
}

import { Text, View } from "@tarojs/components";
import Taro from "@tarojs/taro";
import { HOME_PAGE } from "./navigation";

export type NavSection = "projects" | "notifications" | "settings";

/** Root tabs only; pushed pages keep the native WeChat page stack instead. */
const ITEMS: readonly { id: NavSection; label: string; url: string; root?: boolean }[] = [
  { id: "projects", label: "项目列表", url: HOME_PAGE, root: true },
  { id: "notifications", label: "通知", url: "/pages/focus/index?view=notifications" },
  { id: "settings", label: "设置", url: "/pages/settings/index" },
];

function failed(): void {
  void Taro.showToast({ title: "无法打开页面，请重试", icon: "none" });
}

function navigate(item: (typeof ITEMS)[number]): void {
  // Root tabs are siblings, not a stack: 通知/设置 replace the current page so
  // repeated switches never grow WeChat's 10-page stack (where pushes stop).
  const task = item.root
    ? Taro.reLaunch({ url: item.url })
    : Taro.redirectTo({ url: item.url });
  void task.catch(failed);
}

export function BottomNav({ current, notificationCount = 0 }: {
  current: NavSection;
  notificationCount?: number;
}) {
  const unread = Math.max(0, notificationCount);
  return <View className="bottom-nav chrome-bar" role="navigation" aria-label="主导航">
    {ITEMS.map((item) => {
      const selected = current === item.id;
      const badge = item.id === "notifications" ? unread : 0;
      const label = badge ? `${item.label}（${badge > 99 ? "99+" : badge}）` : item.label;
      return <View key={item.id}
        className={`bottom-nav-item${selected ? " active" : ""}`}
        role="button"
        aria-label={item.id === "notifications" && badge ? `${item.label}，${badge} 条未读` : item.label}
        aria-current={selected ? "page" : undefined}
        hoverClass="button-hover"
        hoverStartTime={0}
        hoverStayTime={100}
        onClick={() => { if (!selected) navigate(item); }}>
        <View className="bottom-nav-indicator" aria-hidden />
        <Text className="bottom-nav-label">{label}</Text>
      </View>;
    })}
  </View>;
}

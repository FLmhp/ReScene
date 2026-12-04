import { Text, View } from "@tarojs/components";
import Taro from "@tarojs/taro";
import { useEffect, useState } from "react";
import {
  currentQueueOwner, hasVerifiedSession, isQueueOwnerCurrent, onSessionChange, queueClient,
} from "./api";
import { HOME_PAGE } from "./navigation";

export type NavSection = "projects" | "notifications" | "settings" | "admin";

const ITEMS: readonly { id: NavSection; label: string; url: string; root?: boolean }[] = [
  { id: "projects", label: "项目", url: HOME_PAGE, root: true },
  { id: "notifications", label: "通知", url: "/pages/focus/index?view=notifications" },
  { id: "settings", label: "设置", url: "/pages/settings/index" },
  { id: "admin", label: "管理员", url: "/pages/admin/index" },
];

type AdminCache = { owner: string; value: boolean };
let adminCache: AdminCache | null = null;
let adminPending: { owner: string; promise: Promise<boolean> } | null = null;

function ownerKey(owner: { id: string; generation: number }): string {
  return `${owner.id}:${owner.generation}`;
}

onSessionChange(() => {
  if (hasVerifiedSession()) return;
  adminCache = null;
  adminPending = null;
});

/**
 * Admin status is shared by every bottom bar in this JS process. A failed
 * request hides the entry instead of blocking the page; the admin route still
 * performs its own permission check before rendering anything.
 */
export function useAdminAccess(): boolean {
  const [admin, setAdmin] = useState(false);
  useEffect(() => {
    const owner = currentQueueOwner();
    if (!owner) return;
    const key = ownerKey(owner);
    if (adminCache?.owner === key) { setAdmin(adminCache.value); return; }
    let active = true;
    const request = adminPending?.owner === key
      ? adminPending.promise
      : (() => {
        const pending = queueClient(owner).getMe()
          .then((me) => {
            const value = me.id === owner.id && me.is_admin;
            if (isQueueOwnerCurrent(owner)) adminCache = { owner: key, value };
            return value;
          })
          .catch(() => false)
          .finally(() => {
            if (adminPending?.promise === pending) adminPending = null;
          });
        adminPending = { owner: key, promise: pending };
        return pending;
      })();
    void request.then((value) => { if (active) setAdmin(value); });
    return () => { active = false; };
  }, []);
  return admin;
}

function navigate(item: (typeof ITEMS)[number]): void {
  const task = item.root
    ? Taro.reLaunch({ url: item.url })
    : Taro.navigateTo({ url: item.url });
  void task.catch(() => undefined);
}

export function BottomNav({ current, notificationCount = 0, includeAdmin = false }: {
  current: NavSection;
  notificationCount?: number;
  includeAdmin?: boolean;
}) {
  const admin = useAdminAccess();
  return <View className="bottom-nav" role="navigation" aria-label="主导航">
    {ITEMS.map((item) => {
      if (item.id === "admin" && !admin && !includeAdmin) return null;
      const selected = current === item.id;
      const badge = item.id === "notifications" ? Math.max(0, notificationCount) : 0;
      const label = badge ? `${item.label}，${badge} 条未读` : item.label;
      return <View key={item.id}
        className={`bottom-nav-item${selected ? " active" : ""}`}
        role="button"
        aria-label={label}
        aria-selected={selected}
        onClick={() => { if (!selected) navigate(item); }}>
        <View className="bottom-nav-indicator" aria-hidden />
        <Text className="bottom-nav-label">{item.label}</Text>
        {badge ? <Text className="bottom-nav-badge" aria-hidden>{badge > 99 ? "99+" : badge}</Text> : null}
      </View>;
    })}
  </View>;
}

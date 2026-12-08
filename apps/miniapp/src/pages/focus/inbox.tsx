import { explainError, isOfflineError, ResceneApiError } from "@rescene/api-client";
import { ANNOUNCEMENT_LEVEL_LABELS, NOTIFICATION_KIND_LABELS, formatDateTime, type AppNotification, type NotificationKind } from "@rescene/schemas";
import { Button, Text, View } from "@tarojs/components";
import Taro, { useDidHide, useDidShow } from "@tarojs/taro";
import { useCallback, useEffect, useRef, useState } from "react";
import { currentQueueOwner, isQueueOwnerCurrent, queueClient } from "../../api";

function errorText(reason: unknown, fallback: string) {
  if (reason instanceof ResceneApiError) return explainError(reason, reason.detail || fallback);
  if (reason instanceof Error) return reason.message;
  return fallback;
}

const LIMIT = 20;
const KINDS: [NotificationKind | "", string][] = [
  ["", "所有类型"],
  ["announcement", "公告"],
  ["job.succeeded", "任务成功"],
  ["job.failed", "任务失败"],
];

function metaText(item: AppNotification): string {
  if (item.kind === "announcement" && item.announcement_level) {
    return `公告 · ${ANNOUNCEMENT_LEVEL_LABELS[item.announcement_level]}`;
  }
  return NOTIFICATION_KIND_LABELS[item.kind as NotificationKind] ?? item.kind;
}

export function NotificationInbox({ onUnreadChange }: { onUnreadChange?: (count: number) => void } = {}) {
  const [items, setItems] = useState<AppNotification[]>([]);
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [kind, setKind] = useState<NotificationKind | "">("");
  const [unread, setUnread] = useState(0);
  const [loading, setLoading] = useState(true);
  const [marking, setMarking] = useState(false);
  const [error, setError] = useState("");
  const [nextOffset, setNextOffset] = useState<number | null>(null);
  const [detail, setDetail] = useState<AppNotification | null>(null);
  const requestId = useRef(0);
  const hidden = useRef(false);
  const markingLock = useRef(false);

  const refresh = useCallback(async (offset = 0) => {
    const owner = currentQueueOwner();
    if (!owner || hidden.current) return;
    const id = ++requestId.current;
    const current = () => !hidden.current && isQueueOwnerCurrent(owner) && requestId.current === id;
    setLoading(true);
    setError("");
    try {
      const api = queueClient(owner);
      const [rows, count] = await Promise.all([
        api.listNotifications(unreadOnly, LIMIT, offset, kind || undefined),
        api.notificationCount().catch(() => undefined),
      ]);
      if (!current()) return;
      setItems((previous) => offset ? [...previous, ...rows.filter((item) => !previous.some((row) => row.id === item.id))] : rows);
      setNextOffset(rows.length === LIMIT ? offset + LIMIT : null);
      if (count !== undefined) setUnread(count);
    } catch (reason) {
      if (current()) setError(errorText(reason, isOfflineError(reason) ? "网络不可用，请联网后重试。" : "加载通知失败，请重试。"));
    } finally {
      if (current()) setLoading(false);
    }
  }, [unreadOnly, kind]);
  const latestRefresh = useRef(refresh);
  latestRefresh.current = refresh;

  useEffect(() => { onUnreadChange?.(unread); }, [onUnreadChange, unread]);
  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => () => { requestId.current += 1; }, []);
  useDidShow(() => {
    if (!hidden.current) return;
    hidden.current = false;
    void latestRefresh.current();
  });
  useDidHide(() => {
    hidden.current = true;
    requestId.current += 1;
  });

  function selectFilters(unread: boolean, nextKind: NotificationKind | "") {
    if (unread === unreadOnly && nextKind === kind) return;
    requestId.current += 1;
    setItems([]);
    setError("");
    setLoading(true);
    setNextOffset(null);
    setUnreadOnly(unread);
    setKind(nextKind);
  }

  async function mark(id?: string) {
    const owner = currentQueueOwner();
    if (!owner || hidden.current || markingLock.current) return;
    markingLock.current = true;
    setMarking(true);
    setError("");
    try {
      await queueClient(owner).markNotificationsRead(id ? [id] : undefined);
      if (hidden.current || !isQueueOwnerCurrent(owner)) return;
      setDetail((item) => item && (!id || item.id === id) ? { ...item, read_at: new Date().toISOString() } : item);
      await latestRefresh.current();
    } catch (reason) {
      if (!hidden.current && isQueueOwnerCurrent(owner)) setError(errorText(reason, "标记已读失败，请重试。"));
    } finally {
      markingLock.current = false;
      if (isQueueOwnerCurrent(owner)) setMarking(false);
    }
  }

  const openDetail = useCallback((item: AppNotification) => {
    if (hidden.current || !currentQueueOwner()) return;
    setError("");
    setDetail(item);
  }, []);

  const viewTask = useCallback((item: AppNotification) => {
    if (hidden.current || !currentQueueOwner()) return;
    if (item.project_id) {
      const url = `/pages/project/index?id=${encodeURIComponent(item.project_id)}${item.job_id ? `&view=tasks&job=${encodeURIComponent(item.job_id)}` : ""}`;
      void Taro.navigateTo({ url }).catch(() => Taro.showToast({ title: "无法打开页面，请重试", icon: "none" }));
    }
  }, []);

  if (detail) {
    return (
      <DetailView
        item={detail}
        marking={marking}
        error={error}
        onBack={() => { setError(""); setDetail(null); }}
        onMark={() => void mark(detail.id)}
        onViewTask={() => void viewTask(detail)}
      />
    );
  }

  return (
    <>
      <View className="page-head">
        <View className="page-head-copy">
          <Text className="title">通知</Text>
          <Text className="page-description">公告与任务结果会显示在这里。</Text>
        </View>
        <View className="page-head-meta">
          <Text className={`status-chip${unread > 0 ? " status-running" : ""}`}>{unread > 0 ? `未读 ${unread}` : "全部已读"}</Text>
          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} 
            className="button ghost compact"
            disabled={marking || unread === 0}
            loading={marking}
            onClick={() => void mark()}
          >
            标记所有可见未读
          </Button>
        </View>
      </View>
      <View className="card">
        <View className="filter-row">
          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className={!unreadOnly ? "button filter-chip" : "button ghost filter-chip"} onClick={() => selectFilters(false, kind)}>
            全部
          </Button>
          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className={unreadOnly ? "button filter-chip" : "button ghost filter-chip"} onClick={() => selectFilters(true, kind)}>
            未读
          </Button>
        </View>
        <View className="chip-row">
          {KINDS.map(([k, label]) => (
            <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} 
              key={k || "all"}
              className={kind === k ? "button filter-chip" : "button ghost filter-chip"}
              onClick={() => selectFilters(unreadOnly, k)}
            >
              {label}
            </Button>
          ))}
        </View>
      </View>
      {error ? (
        <View className="card">
          <Text className="error">{error}</Text>
          <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" onClick={() => void refresh()}>
            重试
          </Button>
        </View>
      ) : null}
      {items.length === 0 && !loading && !error ? <View className="empty-state">
        <Text>{unreadOnly || kind ? "没有符合筛选条件的通知。" : "暂无通知。"}</Text>
        {unreadOnly || kind ? <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" onClick={() => selectFilters(false, "")}>清除筛选</Button> : null}
      </View> : null}
      {items.map((item) => (
        <View className="notification-row" key={item.id} role="button" hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} onClick={() => void openDetail(item)}>
          <View className="notification-head">
            {!item.read_at ? <View className="notification-dot" aria-hidden /> : null}
            <Text className="label">{item.title}</Text>
            {!item.read_at ? <Text className="status-chip">未读</Text> : null}
          </View>
          <Text className="muted">{metaText(item)}</Text>
          <Text className="muted">{formatDateTime(item.created_at)}</Text>
        </View>
      ))}
      {nextOffset !== null && !loading && !marking ? (
        <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" onClick={() => void refresh(nextOffset)}>
          加载更多
        </Button>
      ) : null}
      {loading ? <Text className="muted">加载中…</Text> : null}
    </>
  );
}

function DetailView({
  item,
  marking,
  error,
  onBack,
  onMark,
  onViewTask,
}: {
  item: AppNotification;
  marking: boolean;
  error: string;
  onBack: () => void;
  onMark: () => void;
  onViewTask: () => void;
}) {
  return (
    <View className="card">
      <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact" onClick={onBack}>
        返回列表
      </Button>
      <Text className="section-heading" aria-role="heading">{item.title}</Text>
      <View className="chip-row">
        <Text className="status-chip">{metaText(item)}</Text>
        <Text className="muted">{formatDateTime(item.created_at)}</Text>
      </View>
      <Text>{item.body || ""}</Text>
      {error ? <Text className="error">{error}</Text> : null}
      {!item.read_at ? (
        <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button" loading={marking} onClick={onMark}>
          标记已读
        </Button>
      ) : null}
      {item.project_id ? (
        <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" onClick={onViewTask}>
          {item.job_id ? "查看任务" : "打开项目"}
        </Button>
      ) : null}
    </View>
  );
}

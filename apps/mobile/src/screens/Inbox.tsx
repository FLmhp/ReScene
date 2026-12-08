import { explainError } from "@rescene/api-client";
import type { Palette } from "@rescene/design-tokens";
import {
  ANNOUNCEMENT_LEVEL_LABELS,
  NOTIFICATION_KIND_LABELS,
} from "@rescene/schemas";
import type { AppNotification, NotificationKind, ProjectSummary } from "@rescene/schemas";
import { useCallback, useEffect, useRef, useState } from "react";
import { AppState, Pressable, StyleSheet, View } from "react-native";

import { currentQueueOwner, isQueueOwnerCurrent, queueClient } from "../api";
import { useAppearance } from "../appearance";
import { spacing } from "../theme";
import { Badge, Button, Card, EmptyState, ErrorText, ScaledText as Text, Segmented, useTextStyles } from "../ui";

const PAGE_SIZE = 20;

const READ_FILTERS = [
  { value: "all" as const, label: "全部" },
  { value: "unread" as const, label: "未读" },
] as const;

type ReadFilter = (typeof READ_FILTERS)[number]["value"];

const KIND_FILTERS = [
  { value: "all" as const, label: "所有类型" },
  { value: "announcement" as const, label: NOTIFICATION_KIND_LABELS.announcement },
  { value: "job.succeeded" as const, label: NOTIFICATION_KIND_LABELS["job.succeeded"] },
  { value: "job.failed" as const, label: NOTIFICATION_KIND_LABELS["job.failed"] },
] as const;

type KindFilter = (typeof KIND_FILTERS)[number]["value"];

export function Inbox({
  projects,
  onJob,
  onOpen,
  onUnreadChange,
  onDetailChange,
}: {
  projects: ProjectSummary[];
  onJob?: (jobId: string) => void;
  onOpen: (project: { id: string; name: string }) => void;
  onUnreadChange?: (count: number) => void;
  onDetailChange?: (open: boolean) => void;
}) {
  const { theme } = useAppearance();
  const textStyles = useTextStyles();
  const styles = stylesFor(theme);

  const [readFilter, setReadFilter] = useState<ReadFilter>("all");
  const [kindFilter, setKindFilter] = useState<KindFilter>("all");
  const [items, setItems] = useState<AppNotification[]>([]);
  const [loading, setLoading] = useState(true);
  const [marking, setMarking] = useState(false);
  const [error, setError] = useState("");
  const [unread, setUnread] = useState(0);
  const [nextOffset, setNextOffset] = useState<number | null>(null);
  const [detail, setDetail] = useState<AppNotification | null>(null);
  useEffect(() => { onDetailChange?.(detail !== null); }, [detail, onDetailChange]);

  const generationRef = useRef(0);
  const visible = useRef(true);
  const markingLock = useRef(false);

  const ownerSnapshot = currentQueueOwner();
  const ownerKey = ownerSnapshot ? `${ownerSnapshot.id}:${ownerSnapshot.generation}` : null;
  const kind: NotificationKind | undefined = kindFilter === "all" ? undefined : kindFilter;

  const load = useCallback(async (offset = 0) => {
    const owner = currentQueueOwner();
    if (!owner || !visible.current) return;
    const generation = ++generationRef.current;
    const current = () => visible.current && isQueueOwnerCurrent(owner) && generationRef.current === generation;
    setLoading(true);
    setError("");
    try {
      const api = queueClient(owner);
      const [list, count] = await Promise.all([
        api.listNotifications(readFilter === "unread", PAGE_SIZE, offset, kind),
        api.notificationCount().catch(() => undefined),
      ]);
      if (!current()) return;
      setItems((previous) => offset ? [...previous, ...list.filter((item) => !previous.some((row) => row.id === item.id))] : list);
      setNextOffset(list.length === PAGE_SIZE ? offset + PAGE_SIZE : null);
      if (count !== undefined) {
        setUnread(count);
        onUnreadChange?.(count);
      }
    } catch (reason) {
      if (current()) setError(explainError(reason, "加载通知失败"));
    } finally {
      if (current()) setLoading(false);
    }
  }, [readFilter, kind, onUnreadChange]);
  const latestLoad = useRef(load);
  latestLoad.current = load;

  useEffect(() => {
    setItems([]);
    setDetail(null);
    setUnread(0);
    setNextOffset(null);
    setMarking(false);
    if (!ownerKey) onUnreadChange?.(0);
  }, [ownerKey, onUnreadChange]);
  useEffect(() => { void load(); }, [load, ownerKey]);
  useEffect(() => {
    visible.current = true;
    const subscription = AppState.addEventListener("change", (state) => {
      if (state === "active") {
        visible.current = true;
        void latestLoad.current();
      } else if (state === "background") {
        visible.current = false;
        generationRef.current += 1;
      }
    });
    return () => {
      visible.current = false;
      generationRef.current += 1;
      subscription.remove();
    };
  }, []);

  function selectFilters(read: ReadFilter, nextKind: KindFilter) {
    if (read === readFilter && nextKind === kindFilter) return;
    generationRef.current += 1;
    setItems([]);
    setError("");
    setLoading(true);
    setNextOffset(null);
    setReadFilter(read);
    setKindFilter(nextKind);
  }

  async function mark(id?: string) {
    const owner = currentQueueOwner();
    if (!owner || !visible.current || markingLock.current) return;
    markingLock.current = true;
    setMarking(true);
    setError("");
    try {
      await queueClient(owner).markNotificationsRead(id ? [id] : undefined);
      if (!visible.current || !isQueueOwnerCurrent(owner)) return;
      setDetail((item) => item && (!id || item.id === id) ? { ...item, read_at: new Date().toISOString() } : item);
      await latestLoad.current();
    } catch (reason) {
      if (visible.current && isQueueOwnerCurrent(owner)) setError(explainError(reason, "标记已读失败"));
    } finally {
      markingLock.current = false;
      if (isQueueOwnerCurrent(owner)) setMarking(false);
    }
  }

  function openDetail(item: AppNotification) {
    if (!ownerSnapshot || !isQueueOwnerCurrent(ownerSnapshot) || !visible.current) return;
    setError("");
    setDetail(item);
  }

  function goJob() {
    if (!detail?.job_id || !ownerSnapshot || !isQueueOwnerCurrent(ownerSnapshot) || !visible.current) return;
    onJob?.(detail.job_id);
  }

  function goProject() {
    if (!detail?.project_id || !ownerSnapshot || !isQueueOwnerCurrent(ownerSnapshot) || !visible.current) return;
    const known = projects.find((project) => project.id === detail.project_id);
    onOpen({ id: detail.project_id, name: known?.name ?? "" });
  }

  if (detail) {
    return (
      <View style={{ gap: spacing.md }}>
        <View style={{ alignSelf: "flex-start" }}>
          <Button label="返回通知列表" variant="outline" onPress={() => { setError(""); setDetail(null); }} />
        </View>
        <Card style={[styles.detailCard, !detail.read_at && styles.unreadBorder]}>
          <View style={{ flexDirection: "row", flexWrap: "wrap", gap: spacing.sm }}>
            {!detail.read_at ? <Badge label="未读" variant="default" /> : <Badge label="已读" variant="outline" />}
            <Badge label={NOTIFICATION_KIND_LABELS[detail.kind as NotificationKind] ?? detail.kind} variant="secondary" />
            {detail.announcement_level ? <Badge label={ANNOUNCEMENT_LEVEL_LABELS[detail.announcement_level]} variant="outline" /> : null}
          </View>
          <Text style={[textStyles.heading, { fontSize: 18, lineHeight: 22 }]}>{detail.title}</Text>
          {detail.body ? <Text style={textStyles.body}>{detail.body}</Text> : null}
          <Text style={[textStyles.muted, textStyles.numeric]}>
            {new Date(detail.created_at).toLocaleString()}
          </Text>
        </Card>

        {error ? <ErrorText>{error}</ErrorText> : null}
        {!detail.read_at ? <Button label="标记已读" disabled={marking} onPress={() => void mark(detail.id)} /> : null}

        <View style={{ flexDirection: "row", gap: 12, flexWrap: "wrap" }}>
          {detail.job_id && onJob ? <Button label="查看任务" onPress={goJob} /> : null}
          {detail.project_id ? <Button label="打开项目" tone="ghost" onPress={goProject} /> : null}
        </View>
      </View>
    );
  }

  return (
    <View style={{ gap: spacing.md }}>
      <Card style={{ gap: spacing.md }}>
        <Segmented<ReadFilter>
          value={readFilter}
          onChange={(value) => selectFilters(value, kindFilter)}
          options={READ_FILTERS}
        />
        <Segmented<KindFilter>
          value={kindFilter}
          onChange={(value) => selectFilters(readFilter, value)}
          options={KIND_FILTERS}
        />
        <View style={{ flexDirection: "row", alignItems: "center", gap: spacing.md, flexWrap: "wrap" }}>
          <Text style={[textStyles.muted, { flex: 1, minWidth: 120 }]}>{unread > 0 ? `${unread} 条未读` : "暂无未读通知"}</Text>
          <Button
            label="标记所有可见未读"
            variant="outline"
            disabled={loading || marking || unread === 0}
            onPress={() => void mark()}
          />
        </View>
      </Card>

      {loading && items.length > 0 ? (
        <Text accessibilityLiveRegion="polite" style={textStyles.muted}>
          正在刷新…
        </Text>
      ) : null}

      {error ? (
        <View style={{ gap: 8 }}>
          <ErrorText>{error}</ErrorText>
          <Button label="重试" tone="ghost" onPress={() => void load()} />
        </View>
      ) : null}

      {!error && !loading && items.length === 0 ? <Card style={{ padding: 0 }}>
        <EmptyState description="公告和任务结果会显示在这里。" title="暂无通知" />
      </Card> : null}

      {items.length > 0 ? <Card style={styles.list}>
        {items.map((item, index) => {
          const unreadBadge = !item.read_at ? "未读 · " : "";
          const levelLabel = item.announcement_level
            ? ` · ${ANNOUNCEMENT_LEVEL_LABELS[item.announcement_level]}`
            : "";
          return (
            <Pressable
              key={item.id}
              accessibilityRole="button"
              accessibilityLabel={`${unreadBadge}${
                NOTIFICATION_KIND_LABELS[item.kind as NotificationKind] ?? item.kind
              } · ${item.title}`}
              onPress={() => openDetail(item)}
              style={[styles.row, index === items.length - 1 && styles.rowLast]}
            >
              <View style={styles.unreadColumn}>
                {!item.read_at ? <View style={styles.unreadDot} /> : null}
              </View>
              <View style={styles.rowBody}>
                <Text style={styles.title}>{item.title}</Text>
                <View style={styles.rowMeta}>
                  <Text style={styles.kind}>
                    {NOTIFICATION_KIND_LABELS[item.kind as NotificationKind] ?? item.kind}
                    {levelLabel}
                  </Text>
                  <Text style={[styles.time, textStyles.numeric]}>
                    {new Date(item.created_at).toLocaleString()}
                  </Text>
                </View>
                {item.body ? (
                  <Text numberOfLines={2} style={textStyles.muted}>
                    {item.body}
                  </Text>
                ) : null}
              </View>
              <Text aria-hidden style={styles.chevron}>›</Text>
            </Pressable>
          );
        })}
      </Card> : null}

      {loading && items.length === 0 ? (
        <Text accessibilityLiveRegion="polite" style={textStyles.muted}>
          正在加载通知…
        </Text>
      ) : null}

      {!loading && !marking && !error && nextOffset !== null ? (
        <Button label="加载更多" tone="ghost" onPress={() => void load(nextOffset)} />
      ) : null}
    </View>
  );
}

function createStyleCache<T>(create: (theme: Palette) => T): (theme: Palette) => T {
  const cache = new WeakMap<Palette, T>();
  return (theme) => {
    const cached = cache.get(theme);
    if (cached) return cached;
    const styles = create(theme);
    cache.set(theme, styles);
    return styles;
  };
}

const stylesFor = createStyleCache((theme: Palette) => StyleSheet.create({
  detailCard: { gap: spacing.sm },
  unreadBorder: { borderColor: theme.accent },
  list: { padding: 0, gap: 0, overflow: "hidden" },
  row: {
    flexDirection: "row",
    alignItems: "flex-start",
    gap: spacing.sm,
    minHeight: 64,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.md,
    borderBottomWidth: 1,
    borderBottomColor: theme.divider,
  },
  rowLast: { borderBottomWidth: 0 },
  unreadColumn: { width: 8, paddingTop: 7, alignItems: "center" },
  unreadDot: { width: 8, height: 8, borderRadius: 4, backgroundColor: theme.accent },
  rowBody: { flex: 1, minWidth: 0, gap: 4 },
  rowMeta: { flexDirection: "row", alignItems: "center", flexWrap: "wrap", gap: spacing.sm },
  kind: { color: theme.muted, fontSize: 12, lineHeight: 16 },
  time: { color: theme.muted, fontSize: 12, lineHeight: 16 },
  title: { color: theme.fg, fontSize: 16, lineHeight: 22, fontWeight: "600" },
  chevron: { color: theme.muted, fontSize: 20, lineHeight: 26, marginTop: 1 },
}));

import { explainError, isOfflineError } from "@rescene/api-client";
import { QUEUE_PAUSED, newIdempotencyKey, type QueueOwner } from "@rescene/uploader";
import {
  PROJECT_FILTERS, PROJECT_SORTS, PROJECT_VIEWS, QUICK_ACTION_COPY, arrangeProjects, defaultDirection, formatDateTime,
  projectLibraryPage, projectState, quickActionMatches, type ProjectFilter, type ProjectSummary, type QuickActionDestination,
} from "@rescene/schemas";
import type { Palette } from "@rescene/design-tokens";
import { useCallback, useEffect, useRef, useState } from "react";
import { AppState, Modal, Pressable, ScrollView, StyleSheet, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";

import { client, currentQueueOwner, isQueueOwnerCurrent, queueClient } from "../api";
import { AssetThumbnail } from "../AssetThumbnail";
import { CollectionEmpty, CollectionFooter, CollectionToolbar, PROJECT_STATE_LABELS, useProjectPrefs } from "../collection";
import { Inbox } from "./Inbox";
import { enqueue, replayQueued } from "../queue";
import { useAppearance } from "../appearance";
import { radii, spacing } from "../theme";
import { Button, Card, Chip, ErrorText, Field, ScaledText as Text, Screen, useTextStyles } from "../ui";

type ProjectsPage = "projects" | "new-project" | "claim-invite" | "notifications";
const FORM_WIDTH = { maxWidth: 560, width: "100%" as const, alignSelf: "center" as const };
const ROLE_LABEL = { owner: "所有者", admin: "管理员", member: "成员", viewer: "只读" } as const;

export function ProjectsScreen({ page, onNavigate, onSettings, onBack, onReturnToProject, onOpen, onJob, returnToProject }: {
  page: ProjectsPage | null;
  onNavigate: (page: ProjectsPage) => void;
  onSettings: () => void;
  onBack: () => void;
  onReturnToProject?: () => void;
  returnToProject?: boolean;
  onOpen: (project: { id: string; name: string }) => void;
  onJob?: (jobId: string) => void;
}) {
  const { theme, density, reduceMotion } = useAppearance();
  const textStyles = useTextStyles();
  const styles = stylesFor(theme);
  const [projectPage, setProjectPage] = useState(0);
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState("");
  const [unread, setUnread] = useState(0);
  const [name, setName] = useState("");
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<ProjectFilter>("all");
  const [refreshing, setRefreshing] = useState(false);
  const { prefs, update: updatePrefs, saveError } = useProjectPrefs();
  const [inviteCode, setInviteCode] = useState("");
  const [busy, setBusy] = useState(false);
  const flight = useRef(false);
  const attemptKey = useRef<{ name: string; key: string } | null>(null);
  const replayed = useRef(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [quickOpen, setQuickOpen] = useState(false);
  const [quickQuery, setQuickQuery] = useState("");
  const quickOwner = useRef<QueueOwner | null>(null);

  useEffect(() => {
    if (!quickOpen || !quickOwner.current || isQueueOwnerCurrent(quickOwner.current)) return;
    quickOwner.current = null;
    setQuickOpen(false);
    setQuickQuery("");
  });

  useEffect(() => {
    if (page === "projects") return;
    setQuickOpen(false);
    setQuickQuery("");
  }, [page]);

  const loadUnread = useCallback(async () => {
    try {
      setUnread(await client.notificationCount());
    } catch {
      // Notifications are advisory; a failure must not hide the project list.
    }
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    setListError("");
    try {
      setProjects(await client.listProjectSummaries());
    } catch (reason) {
      setListError(explainError(reason, "加载项目失败"));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); void loadUnread(); }, [load, loadUnread]);

  const previousPage = useRef(page);
  useEffect(() => {
    const returning = previousPage.current !== page && page !== null;
    previousPage.current = page;
    if (!returning || page !== "projects") return;
    void load();
    void loadUnread();
  }, [load, loadUnread, page]);

  const replay = useCallback(() => {
    const owner = currentQueueOwner();
    if (!owner) return;
    void replayQueued(owner, () => undefined).then(({ created, uploaded }) => {
      if (isQueueOwnerCurrent(owner) && (created || uploaded)) void load();
    }).catch(() => undefined);
  }, [load]);

  useEffect(() => {
    if (replayed.current) return;
    replayed.current = true;
    replay();
  }, [replay]);

  useEffect(() => {
    const subscription = AppState.addEventListener("change", (state) => {
      if (state !== "active") return;
      replay();
      void loadUnread();
    });
    return () => subscription.remove();
  }, [loadUnread, page, replay]);

  async function create() {
    const trimmed = name.trim();
    if (!trimmed || flight.current) return;
    const owner = currentQueueOwner();
    if (!owner) { setError(QUEUE_PAUSED); return; }
    const scopedClient = queueClient(owner);
    // Retry with the same key; a different name starts a new operation.
    const attempt = attemptKey.current?.name === trimmed ? attemptKey.current : { name: trimmed, key: newIdempotencyKey() };
    attemptKey.current = attempt;
    flight.current = true;
    setBusy(true);
    setError("");
    try {
      const project = await scopedClient.createProject(trimmed, attempt.key);
      attemptKey.current = null;
      if (!isQueueOwnerCurrent(owner)) return;
      setName("");
      onOpen(project);
      void load();
      void loadUnread();
    } catch (reason) {
      if (!isQueueOwnerCurrent(owner)) return;
      if (isOfflineError(reason)) {
        try {
          await enqueue(owner, {
            kind: "project",
            id: `project-${Date.now()}`,
            name: trimmed,
            createdAt: Date.now(),
            idempotencyKey: attempt.key,
          });
          attemptKey.current = null;
          if (!isQueueOwnerCurrent(owner)) return;
          setName("");
          setNotice("已离线保存，联网后自动创建。");
          onNavigate("projects");
        } catch {
          if (isQueueOwnerCurrent(owner)) setError("保存到本地队列失败。");
        }
      } else {
        setError(explainError(reason, "创建项目失败"));
      }
    } finally {
      flight.current = false;
      setBusy(false);
    }
  }

  async function acceptInvitation() {
    const code = inviteCode.trim();
    if (!code || flight.current) return;
    flight.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await client.acceptInvitation(code);
    } catch (reason) {
      setError(explainError(reason, "领取邀请失败"));
      return;
    } finally {
      flight.current = false;
      setBusy(false);
    }
    setInviteCode("");
    setSearch("");
    setProjectPage(0);
    setNotice("已领取邀请。");
    onNavigate("projects");
    void load();
    void loadUnread();
  }

  if (page === null) return null;
  const rowPadding = density === "compact" ? spacing.sm : spacing.md;
  const quickMatches = quickActionMatches(projects, quickQuery);
  const closeQuick = () => { setQuickOpen(false); setQuickQuery(""); };
  const openQuick = () => {
    const owner = currentQueueOwner();
    if (!owner) return;
    quickOwner.current = owner;
    setQuickQuery("");
    setQuickOpen(true);
  };
  const runQuickAction = (destination: QuickActionDestination) => {
    closeQuick();
    if (!quickOwner.current || !isQueueOwnerCurrent(quickOwner.current)) return;
    if (destination === "settings") onSettings();
    else onNavigate(destination);
  };
  const openQuickProject = (item: ProjectSummary) => {
    closeQuick();
    if (!quickOwner.current || !isQueueOwnerCurrent(quickOwner.current)) return;
    onOpen({ id: item.id, name: item.name });
  };
  const arranged = arrangeProjects(projects, { query: search, filter, sort: prefs.sort, direction: prefs.direction });
  const library = projectLibraryPage(arranged, "", projectPage);
  const projectSortLabel = PROJECT_SORTS.find((option) => option.id === prefs.sort)?.label ?? "";
  const filtered = search.trim().length > 0 || filter !== "all";
  const clearFilters = () => { setSearch(""); setFilter("all"); setProjectPage(0); };
  const refreshProjects = () => {
    setRefreshing(true);
    void load().finally(() => setRefreshing(false));
  };
  const statusOf = (item: ProjectSummary) => {
    const state = projectState(item);
    return {
      state,
      label: PROJECT_STATE_LABELS[state],
      color: state === "failed" ? theme.danger : state === "running" ? theme.accent : state === "done" ? theme.success : theme.muted,
      updated: formatDateTime(item.latest_job?.updated_at) || formatDateTime(item.created_at),
    };
  };
  const titles: Record<ProjectsPage, string> = {
    projects: "项目列表", "new-project": "新建项目", "claim-invite": "领取邀请",
    notifications: "通知",
  };
  const rootPage = page === "projects" || page === "notifications";
  return (
    <>
      <Screen
      scroll
      title={titles[page]}
      onBack={rootPage ? (returnToProject ? onReturnToProject ?? onBack : undefined) : onBack}
      onRefresh={page === "projects" ? refreshProjects : undefined}
      refreshing={refreshing}
      backLabel={returnToProject && rootPage ? "返回项目" : "返回"}
      navigation={page === "notifications" ? <View style={{ flexDirection: "row", gap: 8, flexWrap: "wrap", paddingHorizontal: 16, paddingBottom: 12 }}>
        <Button label="项目列表" tone="ghost" onPress={() => onNavigate("projects")} />
        <Button label="设置" tone="ghost" onPress={onSettings} />
      </View> : undefined}
    >
      {error ? <ErrorText>{error}</ErrorText> : null}
      {notice ? <Text accessibilityLiveRegion="polite" style={textStyles.muted}>{notice}</Text> : null}
      {page === "projects" ? <>
        <Button accessibilityLabel={QUICK_ACTION_COPY.title} label={QUICK_ACTION_COPY.title} tone="ghost" onPress={openQuick} />
        <View style={{ flexDirection: "row", gap: 16, flexWrap: "wrap", alignItems: "center" }}>
          <Button label="新建项目" onPress={() => onNavigate("new-project")} />
          <Pressable accessibilityRole="button" onPress={() => onNavigate("claim-invite")}
            style={{ justifyContent: "center", minHeight: 44, paddingHorizontal: 4 }}>
            <Text style={{ color: theme.accent, fontSize: 16, lineHeight: 22, fontWeight: "600" }}>领取邀请</Text>
          </Pressable>
        </View>
        <View style={{ flexDirection: "row", justifyContent: "flex-end", gap: 8, flexWrap: "wrap" }}>
          <Button accessibilityLabel="通知" label={unread ? `通知（${unread}）` : "通知"} tone="ghost" onPress={() => onNavigate("notifications")} />
          <Button label="设置" tone="ghost" onPress={onSettings} />
        </View>
        <CollectionToolbar
          direction={prefs.direction}
          filter={filter}
          filters={PROJECT_FILTERS}
          onDirection={() => updatePrefs({ ...prefs, direction: prefs.direction === "asc" ? "desc" : "asc" })}
          onFilter={(value) => { setFilter(value); setProjectPage(0); }}
          onSearch={(value) => { setSearch(value); setProjectPage(0); }}
          onSort={(value) => { updatePrefs({ ...prefs, sort: value, direction: defaultDirection(PROJECT_SORTS, value) }); setProjectPage(0); }}
          onView={(value) => updatePrefs({ ...prefs, view: value })}
          search={search}
          searchLabel="搜索项目"
          searchPlaceholder="搜索项目"
          sort={prefs.sort}
          sorts={PROJECT_SORTS}
          view={prefs.view}
          views={PROJECT_VIEWS}
        />
        {saveError ? <Text accessibilityRole="alert" style={textStyles.error}>{saveError}</Text> : null}
        {loading ? <Text accessibilityLiveRegion="polite" style={textStyles.muted}>正在加载项目…</Text> : null}
        {listError ? <Card><ErrorText>{listError}</ErrorText><Button label="重新加载" onPress={() => void load()} tone="ghost" /></Card> : null}
        {!loading && !listError && arranged.length === 0 ? <CollectionEmpty empty="还没有项目。创建第一个项目开始上传素材。" filtered={filtered} onClear={clearFilters} /> : null}
        {!listError && arranged.length > 0 ? (prefs.view === "tiles" ? <View style={styles.tiles}>
          {Array.from({ length: Math.ceil(library.items.length / 2) }, (_, row) => library.items.slice(row * 2, row * 2 + 2)).map((pair, row) => (
            <View key={row} style={styles.tileRow}>
              {pair.map((item) => {
                const status = statusOf(item);
                return <Pressable
                  accessibilityHint="打开项目"
                  accessibilityLabel={item.name}
                  accessibilityRole="button"
                  key={item.id}
                  onPress={() => onOpen(item)}
                  style={styles.tile}
                >
                  {item.cover ? <View style={styles.tileCover}><AssetThumbnail asset={item.cover} fill /></View> :
                    <View style={[styles.tileCover, styles.projectCoverEmpty]}><Text aria-hidden style={styles.projectInitial}>{item.name.slice(0, 1)}</Text></View>}
                  <View style={styles.tileTitleRow}>
                    <Text numberOfLines={1} style={[textStyles.heading, { flex: 1, minWidth: 0 }]}>{item.name}</Text>
                    <Chip color={status.color} label={status.label} />
                  </View>
                  <Text numberOfLines={1} style={[textStyles.muted, textStyles.numeric]}>{item.asset_count} 张素材</Text>
                </Pressable>;
              })}
              {pair.length === 1 ? <View style={styles.tileSpacer} /> : null}
            </View>
          ))}
        </View> : <Card style={styles.projectList}>
          {library.items.map((item, index) => {
            const status = statusOf(item);
            const last = index === library.items.length - 1;
            if (prefs.view === "compact") return <Pressable
              accessibilityHint="打开项目"
              accessibilityLabel={item.name}
              accessibilityRole="button"
              key={item.id}
              onPress={() => onOpen(item)}
              style={[styles.projectRow, styles.projectRowCompact, last && styles.projectRowLast]}
            >
              <Text numberOfLines={1} style={[textStyles.body, { flex: 1, minWidth: 0 }]}>{item.name}</Text>
              <View style={styles.rowEnd}>
                <Chip color={status.color} label={status.label} />
                <Text aria-hidden style={styles.chevron}>›</Text>
              </View>
            </Pressable>;
            return <Pressable
              accessibilityHint="打开项目"
              accessibilityLabel={item.name}
              accessibilityRole="button"
              key={item.id}
              onPress={() => onOpen(item)}
              style={[styles.projectRow, { paddingVertical: rowPadding }, last && styles.projectRowLast]}
            >
              {item.cover ? <View style={styles.projectCover}><AssetThumbnail asset={item.cover} fill /></View> :
                <View style={[styles.projectCover, styles.projectCoverEmpty]}><Text aria-hidden style={styles.projectInitial}>{item.name.slice(0, 1)}</Text></View>}
              <View style={styles.projectBody}>
                <Text numberOfLines={1} style={textStyles.heading}>{item.name}</Text>
                <View style={styles.projectMeta}>
                  <Chip color={status.color} label={status.label} />
                  <Chip label={ROLE_LABEL[item.effective_role]} />
                  <Text numberOfLines={1} style={[textStyles.muted, textStyles.numeric]}>
                    {item.asset_count} 张素材 · {prefs.view === "detail" ? `${item.job_count} 个任务` : status.updated}
                  </Text>
                </View>
                {prefs.view === "detail" ? <Text numberOfLines={1} style={[textStyles.muted, textStyles.numeric]}>更新 {status.updated} · 创建 {formatDateTime(item.created_at)}</Text> : null}
              </View>
              {prefs.view === "list" ? <Text aria-hidden style={styles.chevron}>›</Text> : null}
            </Pressable>;
          })}
        </Card>) : null}
        {!listError && projects.length > 0 ? <CollectionFooter direction={prefs.direction} noun="个项目" shown={arranged.length} sortLabel={projectSortLabel} total={projects.length} /> : null}
        {!listError && library.pages > 1 ? <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 10, alignItems: "center" }}>
          <Button label="上一页" tone="ghost" disabled={library.index === 0} onPress={() => setProjectPage(library.index - 1)} />
          <Text style={[textStyles.muted, textStyles.numeric]}>第 {library.index + 1} / {library.pages} 页</Text>
          <Button label="下一页" tone="ghost" disabled={library.index + 1 >= library.pages} onPress={() => setProjectPage(library.index + 1)} />
        </View> : null}
      </> : null}
      {page === "new-project" ? <Card style={FORM_WIDTH}>
        <Field label="项目名称" value={name} onChangeText={setName} placeholder="例如：街角重建" />
        <Button accessibilityLabel="创建项目" disabled={busy || !name.trim()} label="创建项目" onPress={create} />
      </Card> : null}
      {page === "claim-invite" ? <Card style={FORM_WIDTH}>
        <Field label="领取码" value={inviteCode} onChangeText={setInviteCode} autoComplete="off" />
        <Button disabled={busy || !inviteCode.trim()} label="领取邀请" onPress={acceptInvitation} />
      </Card> : null}
      {page === "notifications" ? (
        <Inbox projects={projects} onJob={onJob} onOpen={onOpen} onUnreadChange={setUnread} />
      ) : null}
      </Screen>
      {page === "projects" ? <Modal
        animationType={reduceMotion ? "none" : "fade"}
        onRequestClose={closeQuick}
        statusBarTranslucent
        visible={quickOpen}
      >
        <SafeAreaView accessibilityViewIsModal style={styles.quickScreen}>
          <View style={styles.quickHeader}>
            <Text accessibilityRole="header" style={textStyles.heading}>{QUICK_ACTION_COPY.title}</Text>
            <Pressable
              accessibilityLabel="关闭快速操作"
              accessibilityRole="button"
              hitSlop={8}
              onPress={closeQuick}
              style={styles.quickClose}
            >
              <Text style={styles.quickCloseText}>关闭</Text>
            </Pressable>
          </View>
          <ScrollView
            contentContainerStyle={styles.quickContent}
            keyboardShouldPersistTaps="handled"
            style={styles.quickScroll}
          >
            <Field
              label="搜索"
              value={quickQuery}
              onChangeText={setQuickQuery}
              placeholder={QUICK_ACTION_COPY.search}
            />
            {quickMatches.actions.length > 0 || quickMatches.projects.length > 0 ? <Card style={styles.quickGroup}>
              {quickMatches.actions.map((action, index) => <Pressable
                accessibilityLabel={action.label}
                accessibilityRole="button"
                key={action.id}
                onPress={() => runQuickAction(action.id)}
                style={[styles.quickRow, { paddingVertical: rowPadding }, index === quickMatches.actions.length - 1 && quickMatches.projects.length === 0 && styles.quickRowLast]}
              >
                <Text style={styles.quickRowText}>{action.label}</Text>
                <Text aria-hidden style={styles.chevron}>›</Text>
              </Pressable>)}
              {quickMatches.projects.map((item, index) => <Pressable
                accessibilityHint="打开项目"
                accessibilityLabel={item.name}
                accessibilityRole="button"
                key={item.id}
                onPress={() => openQuickProject(item)}
                style={[styles.quickRow, { paddingVertical: rowPadding }, index === quickMatches.projects.length - 1 && styles.quickRowLast]}
              >
                <Text numberOfLines={1} style={styles.quickRowText}>{item.name}</Text>
                <Text aria-hidden style={styles.chevron}>›</Text>
              </Pressable>)}
            </Card> : <Text accessibilityLiveRegion="polite" style={styles.quickEmpty}>{QUICK_ACTION_COPY.noResults}</Text>}
          </ScrollView>
        </SafeAreaView>
      </Modal> : null}
    </>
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
  quickScreen: { flex: 1, backgroundColor: theme.bg },
  quickHeader: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    gap: spacing.md,
    minHeight: 56,
    paddingHorizontal: spacing.lg,
    borderBottomWidth: 1,
    borderBottomColor: theme.divider,
  },
  quickClose: { minHeight: 44, minWidth: 44, alignItems: "center", justifyContent: "center", paddingHorizontal: 4 },
  quickCloseText: { color: theme.accent, fontSize: 16, lineHeight: 22, fontWeight: "600" },
  quickScroll: { flex: 1 },
  quickContent: { width: "100%", maxWidth: 680, alignSelf: "center", padding: spacing.lg, gap: spacing.lg },
  quickGroup: { padding: 0, gap: 0, overflow: "hidden" },
  quickRow: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    gap: spacing.md,
    minHeight: 44,
    paddingHorizontal: spacing.lg,
    borderBottomWidth: 1,
    borderBottomColor: theme.divider,
  },
  quickRowLast: { borderBottomWidth: 0 },
  quickRowText: { flex: 1, color: theme.fg, fontSize: 16, lineHeight: 22 },
  quickEmpty: { color: theme.muted, fontSize: 14, lineHeight: 20, textAlign: "center" },
  projectList: { padding: 0, gap: 0, overflow: "hidden" },
  projectRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.md,
    minHeight: 72,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.md,
    borderBottomWidth: 1,
    borderBottomColor: theme.divider,
  },
  projectRowLast: { borderBottomWidth: 0 },
  projectRowCompact: { minHeight: 44, paddingVertical: 4 },
  rowEnd: { flexDirection: "row", alignItems: "center", gap: spacing.sm, flexShrink: 0 },
  tiles: { gap: spacing.md },
  tileRow: { flexDirection: "row", gap: spacing.md },
  tile: { flex: 1, minWidth: 0, gap: 4 },
  tileSpacer: { flex: 1 },
  tileCover: { width: "100%", aspectRatio: 4 / 3, borderRadius: radii.md, overflow: "hidden", backgroundColor: theme.bgDeep },
  tileTitleRow: { flexDirection: "row", alignItems: "center", gap: spacing.sm },
  projectCover: { width: 56, height: 56, borderRadius: radii.md, overflow: "hidden", backgroundColor: theme.bgDeep, flexShrink: 0 },
  projectCoverEmpty: { alignItems: "center", justifyContent: "center" },
  projectInitial: { color: theme.muted, fontSize: 20, lineHeight: 26, fontWeight: "600" },
  projectBody: { flex: 1, minWidth: 0, gap: 4 },
  projectMeta: { flexDirection: "row", alignItems: "center", flexWrap: "wrap", gap: spacing.sm },
  chevron: { color: theme.muted, fontSize: 22, lineHeight: 26, marginLeft: 2 },
}));

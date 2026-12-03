import {
  ASSET_PREFS_KEY,
  PROJECT_PREFS_KEY,
  collectionSummary,
  parseAssetPrefs,
  parseProjectPrefs,
  type AssetSortKey,
  type AssetView,
  type CollectionPrefs,
  type ProjectSortKey,
  type ProjectView,
  type SortDirection,
} from "@rescene/schemas";
import * as FileSystem from "expo-file-system/legacy";
import { useCallback, useEffect, useRef, useState } from "react";
import { Modal, Pressable, ScrollView, StyleSheet, TextInput, View } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { useAppearance } from "./appearance";
import { radii, spacing } from "./theme";
import { Button, ScaledText as Text, useTextStyles } from "./ui";
import type { Palette } from "@rescene/design-tokens";

export const PROJECT_STATE_LABELS = {
  running: "重建中",
  done: "已完成",
  failed: "失败",
  idle: "未开始",
} as const;

export function formatSize(bytes: number): string {
  return `${(bytes / 1024 ** 2).toFixed(1)} MiB`;
}

/**
 * View, sort and direction are device preferences: the same files and JSON
 * shape as the display preferences, so a reinstall starts from the defaults.
 */
function useCollectionPrefs<V extends string, S extends string>(
  key: string,
  parse: (raw: string | null | undefined) => CollectionPrefs<V, S>,
) {
  const [prefs, setPrefs] = useState<CollectionPrefs<V, S>>(() => parse(null));
  const [saveError, setSaveError] = useState("");
  const touched = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => {
    let active = true;
    void FileSystem.readAsStringAsync(`${FileSystem.documentDirectory}${key}.json`).then((raw) => {
      if (active && !touched.current) setPrefs(parse(raw));
    }).catch(() => undefined);
    return () => { active = false; };
  }, [key, parse]);
  const update = useCallback((next: CollectionPrefs<V, S>) => {
    touched.current = true;
    setPrefs(next);
    void FileSystem.writeAsStringAsync(`${FileSystem.documentDirectory}${key}.json`, JSON.stringify(next)).then(() => {
      if (mounted.current) setSaveError("");
    }).catch(() => {
      if (mounted.current) setSaveError("未能保存到此设备");
    });
  }, [key]);
  return { prefs, update, saveError };
}

export const useProjectPrefs = () => useCollectionPrefs<ProjectView, ProjectSortKey>(PROJECT_PREFS_KEY, parseProjectPrefs);
export const useAssetPrefs = () => useCollectionPrefs<AssetView, AssetSortKey>(ASSET_PREFS_KEY, parseAssetPrefs);

type Option<T extends string> = { id: T; label: string };

export function CollectionToolbar<V extends string, S extends string, F extends string>({
  search, onSearch, searchLabel, searchPlaceholder,
  filter, filters, onFilter,
  sort, sorts, onSort,
  direction, onDirection,
  view, views, onView,
}: {
  search: string;
  onSearch: (value: string) => void;
  searchLabel: string;
  searchPlaceholder: string;
  filter: F;
  filters: readonly Option<F>[];
  onFilter: (value: F) => void;
  sort: S;
  sorts: readonly (Option<S> & { direction: SortDirection })[];
  onSort: (value: S) => void;
  direction: SortDirection;
  onDirection: () => void;
  view: V;
  views: readonly Option<V>[];
  onView: (value: V) => void;
}) {
  const { theme, scale, reduceMotion } = useAppearance();
  const styles = stylesFor(theme);
  const sortLabel = sorts.find((option) => option.id === sort)?.label ?? "";
  const filterLabel = filters.find((option) => option.id === filter)?.label ?? "";
  const directionLabel = direction === "asc" ? "升序，点击改为降序" : "降序，点击改为升序";

  return <View style={styles.bar} accessibilityLabel="显示与排序" accessibilityRole="toolbar">
    <TextInput
      accessibilityLabel={searchLabel}
      autoCapitalize="none"
      autoCorrect={false}
      onChangeText={onSearch}
      placeholder={searchPlaceholder}
      placeholderTextColor={theme.muted}
      returnKeyType="search"
      style={[styles.search, { color: theme.fg, fontSize: 16 * scale, lineHeight: 22 * scale }]}
      value={search}
    />
    <View style={styles.row}>
      <Select
        flex={1}
        label="筛选"
        onChange={onFilter}
        options={filters}
        reduceMotion={reduceMotion}
        theme={theme}
        value={filter}
        valueLabel={filterLabel}
      />
      <Select
        flex={1.6}
        label="排序方式"
        onChange={onSort}
        options={sorts.map((option) => ({ id: option.id, label: `排序：${option.label}` }))}
        reduceMotion={reduceMotion}
        theme={theme}
        value={sort}
        valueLabel={`排序：${sortLabel}`}
      />
      <Pressable
        accessibilityLabel={directionLabel}
        accessibilityRole="button"
        onPress={onDirection}
        style={styles.iconButton}
      >
        <Text aria-hidden style={[styles.iconText, { color: theme.fg }]}>{direction === "asc" ? "↑" : "↓"}</Text>
      </Pressable>
    </View>
    <View accessibilityLabel="显示方式" accessibilityRole="tablist" style={styles.segmented}>
      {views.map((option) => {
        const selected = option.id === view;
        return <Pressable
          accessibilityLabel={option.label}
          accessibilityRole="tab"
          accessibilityState={{ selected }}
          key={option.id}
          onPress={() => onView(option.id)}
          style={[styles.segment, selected && styles.segmentActive]}
        >
          <Text numberOfLines={1} style={[styles.segmentText, selected && styles.segmentTextActive]}>
            {option.label}
          </Text>
        </Pressable>;
      })}
    </View>
  </View>;
}

function Select<T extends string>({
  label, value, valueLabel, options, onChange, flex, theme, reduceMotion,
}: {
  label: string;
  value: T;
  valueLabel: string;
  options: readonly Option<T>[];
  onChange: (value: T) => void;
  flex: number;
  theme: Palette;
  reduceMotion: boolean;
}) {
  const styles = stylesFor(theme);
  const textStyles = useTextStyles();
  const insets = useSafeAreaInsets();
  const [open, setOpen] = useState(false);
  const close = () => setOpen(false);
  return <>
    <Pressable
      accessibilityHint="打开选项"
      accessibilityLabel={`${label}：${valueLabel}`}
      accessibilityRole="button"
      onPress={() => setOpen(true)}
      style={[styles.select, { flex }]}
    >
      <Text numberOfLines={1} style={styles.selectText}>{valueLabel}</Text>
      <Text aria-hidden style={[styles.selectChevron, { color: theme.muted }]}>▾</Text>
    </Pressable>
    <Modal
      animationType={reduceMotion ? "none" : "fade"}
      onRequestClose={close}
      statusBarTranslucent
      transparent
      visible={open}
    >
      <View style={styles.modalRoot}>
        <Pressable accessibilityLabel={`关闭${label}`} accessibilityRole="button" onPress={close} style={[StyleSheet.absoluteFill, { backgroundColor: theme.overlay }]} />
        <View style={[styles.sheet, { paddingBottom: spacing.lg + insets.bottom }]}>
          <View style={styles.sheetHeader}>
            <Text accessibilityRole="header" style={textStyles.heading}>{label}</Text>
            <Pressable accessibilityLabel="关闭" accessibilityRole="button" hitSlop={8} onPress={close} style={styles.sheetClose}>
              <Text style={styles.sheetCloseText}>关闭</Text>
            </Pressable>
          </View>
          <ScrollView keyboardShouldPersistTaps="handled" style={styles.sheetScroll}>
            {options.map((option) => {
              const selected = option.id === value;
              return <Pressable
                accessibilityRole="radio"
                accessibilityState={{ checked: selected }}
                key={option.id}
                onPress={() => { onChange(option.id); close(); }}
                style={[styles.option, selected && styles.optionActive]}
              >
                <Text style={[styles.optionText, selected && styles.optionTextActive]}>{option.label}</Text>
                {selected ? <Text aria-hidden style={styles.optionCheck}>✓</Text> : null}
              </Pressable>;
            })}
          </ScrollView>
        </View>
      </View>
    </Modal>
  </>;
}

export function CollectionFooter({ shown, total, noun, sortLabel, direction }: {
  shown: number;
  total: number;
  noun: string;
  sortLabel: string;
  direction: SortDirection;
}) {
  const { theme } = useAppearance();
  const textStyles = useTextStyles();
  return <Text accessibilityLiveRegion="polite" style={[textStyles.muted, textStyles.numeric, { color: theme.muted }]}>
    {collectionSummary(shown, total, noun, sortLabel, direction)}
  </Text>;
}

export function CollectionEmpty({ filtered, empty, onClear }: { filtered: boolean; empty: string; onClear: () => void }) {
  const textStyles = useTextStyles();
  return <View style={{ gap: spacing.sm, paddingVertical: spacing.lg }}>
    <Text accessibilityLiveRegion="polite" style={textStyles.muted}>{filtered ? "没有符合条件的内容。" : empty}</Text>
    {filtered ? <View style={{ alignSelf: "flex-start" }}><Button label="清除筛选" onPress={onClear} tone="ghost" /></View> : null}
  </View>;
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
  bar: { gap: spacing.sm },
  search: {
    minHeight: 44,
    paddingHorizontal: spacing.md,
    paddingVertical: 8,
    borderWidth: 1,
    borderColor: theme.border,
    borderRadius: radii.md,
    backgroundColor: theme.panel,
  },
  row: { flexDirection: "row", alignItems: "stretch", gap: spacing.sm },
  select: {
    minHeight: 44,
    flexDirection: "row",
    alignItems: "center",
    gap: 4,
    minWidth: 0,
    paddingHorizontal: spacing.md,
    borderWidth: 1,
    borderColor: theme.border,
    borderRadius: radii.md,
    backgroundColor: theme.panel,
  },
  selectText: { flex: 1, minWidth: 0, color: theme.fg, fontSize: 14, lineHeight: 20 },
  selectChevron: { fontSize: 12, lineHeight: 16 },
  iconButton: {
    width: 44,
    minHeight: 44,
    alignItems: "center",
    justifyContent: "center",
    borderWidth: 1,
    borderColor: theme.border,
    borderRadius: radii.md,
    backgroundColor: theme.panel,
  },
  iconText: { fontSize: 18, lineHeight: 22, fontWeight: "600" },
  segmented: {
    flexDirection: "row",
    gap: 2,
    padding: 2,
    borderWidth: 1,
    borderColor: theme.border,
    borderRadius: radii.md,
    backgroundColor: theme.panelAlt,
  },
  segment: {
    flex: 1,
    minWidth: 44,
    minHeight: 44,
    alignItems: "center",
    justifyContent: "center",
    paddingHorizontal: 6,
    borderRadius: radii.sm,
  },
  segmentActive: { backgroundColor: theme.panel, borderWidth: 1, borderColor: theme.borderSoft },
  segmentText: { color: theme.muted, fontSize: 13, lineHeight: 18, fontWeight: "500" },
  segmentTextActive: { color: theme.fg, fontWeight: "600" },
  modalRoot: { flex: 1, justifyContent: "flex-end" },
  sheet: {
    gap: spacing.sm,
    maxHeight: "82%",
    paddingTop: spacing.md,
    paddingHorizontal: spacing.lg,
    borderTopLeftRadius: radii.lg,
    borderTopRightRadius: radii.lg,
    borderTopWidth: 1,
    borderColor: theme.divider,
    backgroundColor: theme.panel,
  },
  sheetHeader: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", gap: spacing.md, minHeight: 44 },
  sheetClose: { minHeight: 44, minWidth: 44, alignItems: "flex-end", justifyContent: "center" },
  sheetCloseText: { color: theme.accent, fontSize: 16, lineHeight: 22, fontWeight: "600" },
  sheetScroll: { flexGrow: 0 },
  option: {
    minHeight: 48,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    gap: spacing.md,
    paddingHorizontal: spacing.md,
    borderBottomWidth: 1,
    borderBottomColor: theme.divider,
  },
  optionActive: { backgroundColor: theme.surfaceStrong },
  optionText: { color: theme.fg, fontSize: 16, lineHeight: 22 },
  optionTextActive: { fontWeight: "600" },
  optionCheck: { color: theme.accent, fontSize: 16, lineHeight: 22, fontWeight: "700" },
}));

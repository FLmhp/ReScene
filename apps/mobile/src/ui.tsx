import {
  COLORWAY_OPTIONS,
  DEFAULT_COLORWAY,
  DEFAULT_PRIMARY,
  DISPLAY_COPY,
  DENSITY_OPTIONS,
  FONT_SIZE_OPTIONS,
  LOG_FONT_OPTIONS,
  LOG_FONT_SIZE_OPTIONS,
  MOTION_OPTIONS,
  PANEL_OPTIONS,
  THEME_OPTIONS,
  appearanceSection,
  colorDraft,
  colorwayPrimary,
  modeColorsForDisplay,
  parseColorDraft,
  resolveDisplayPalette,
  resolveModePalette,
  type AppearanceSectionId,
  type ColorDraft,
  type Colorway,
  type ModeColors,
  type Palette,
} from "@rescene/design-tokens";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  ActivityIndicator,
  Alert,
  Image,
  Platform,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Switch,
  Text as NativeText,
  TextInput,
  View,
  type LayoutChangeEvent,
  type NativeScrollEvent,
  type NativeSyntheticEvent,
  type ScrollViewInstance,
  type StyleProp,
  type TextInputProps,
  type TextProps,
  type ViewStyle,
} from "react-native";

import { useAppearance } from "./appearance";
import { radii, spacing } from "./theme";

const LIGHT_DARK_OPTIONS = [{ value: "light", label: "浅色" }, { value: "dark", label: "深色" }] as const;

export function ScaledText({ style, ...props }: TextProps) {
  const { scale } = useAppearance();
  const flattened = StyleSheet.flatten(style);
  return <NativeText {...props} style={[style, { fontSize: (flattened?.fontSize ?? 14) * scale, ...(flattened?.lineHeight === undefined ? {} : { lineHeight: flattened.lineHeight * scale }) }]} />;
}
const Text = ScaledText;

/** Logs scale once from their own preference, independent of the interface scale. */
export function LogText({ style, ...props }: TextProps) {
  const { logScale, logFont } = useAppearance();
  const flattened = { ...(StyleSheet.flatten(style) ?? {}) };
  delete flattened.fontFamily;
  return <NativeText {...props} style={[
    flattened,
    {
      fontSize: (flattened.fontSize ?? 12) * logScale,
      ...(flattened.lineHeight === undefined ? {} : { lineHeight: flattened.lineHeight * logScale }),
    },
    logFont === "monospace" ? { fontFamily: Platform.select({ ios: "Menlo", android: "monospace", default: "monospace" }) } : null,
  ]} />;
}

export function Screen({
  children, title, scroll = false, footer, onBack, backLabel = "返回", navigation, toolbar, scrollReset, scrollToY,
  refreshing, onRefresh, onScroll,
}: {
  children: ReactNode;
  title: string;
  scroll?: boolean;
  footer?: ReactNode;
  onBack?: () => void;
  backLabel?: string;
  navigation?: ReactNode;
  toolbar?: ReactNode;
  scrollReset?: number;
  scrollToY?: number | null;
  refreshing?: boolean;
  onRefresh?: () => void;
  onScroll?: (event: NativeSyntheticEvent<NativeScrollEvent>) => void;
}) {
  const { theme } = useAppearance();
  const styles = stylesFor(theme);
  const scroller = useRef<ScrollViewInstance>(null);
  const lastScrollTo = useRef<number | null>(null);
  useEffect(() => {
    if (scrollReset === undefined) return;
    scroller.current?.scrollTo({ y: 0, animated: false });
  }, [scrollReset]);
  useEffect(() => {
    if (scrollToY === undefined || scrollToY === null) {
      lastScrollTo.current = null;
      return;
    }
    if (lastScrollTo.current === scrollToY) return;
    lastScrollTo.current = scrollToY;
    const frame = requestAnimationFrame(() => {
      scroller.current?.scrollTo({ y: Math.max(0, scrollToY), animated: false });
    });
    return () => cancelAnimationFrame(frame);
  }, [scrollToY]);
  const header = <ChromeSurface>
    <View style={styles.header}>
      {onBack ? <Pressable
        accessibilityRole="button"
        accessibilityLabel={backLabel}
        hitSlop={8}
        onPress={onBack}
        style={styles.backButton}
      ><Text style={styles.backText}>{backLabel}</Text></Pressable> : <Image accessible={false} source={require("../assets/icon.png")} style={styles.brand} />}
      <Text accessibilityRole="header" numberOfLines={1} style={styles.title}>{title}</Text>
    </View>
    {navigation}
    {toolbar}
  </ChromeSurface>;
  return (
    <View style={styles.stage}>
      {header}
      {scroll ? <ScrollView
        contentContainerStyle={styles.scrollContent}
        keyboardShouldPersistTaps="handled"
        onScroll={onScroll}
        ref={scroller}
        refreshControl={onRefresh ? <RefreshControl
          colors={[theme.accent]}
          onRefresh={onRefresh}
          refreshing={refreshing === true}
          tintColor={theme.accent}
        /> : undefined}
        scrollEventThrottle={onScroll ? 16 : undefined}
        style={styles.scroll}
      >{children}</ScrollView> : <View style={styles.screen}>{children}</View>}
      {footer ? <ChromeSurface>{footer}</ChromeSurface> : null}
    </View>
  );
}

/** Flat application chrome: panel surface with 1px hairlines, never glass. */
function ChromeSurface({ children }: { children: ReactNode }) {
  const { theme, display } = useAppearance();
  return <View style={{
    backgroundColor: display.surface === "solid" ? theme.panel : theme.panelAlt,
    borderColor: theme.divider,
    borderTopWidth: 1,
    borderBottomWidth: 1,
  }}>{children}</View>;
}

const chipStyles = StyleSheet.create({
  chip: { flexDirection: "row", alignItems: "center", gap: 6, minHeight: 24, paddingHorizontal: 8, borderRadius: radii.full, alignSelf: "flex-start" },
  dot: { width: 8, height: 8, borderRadius: 4 },
  text: { fontSize: 12, lineHeight: 16, fontWeight: "600" },
});

export function Chip({ label, color, dot = false }: { label: string; color?: string; dot?: boolean }) {
  const { theme } = useAppearance();
  const tone = color ?? theme.muted;
  return <View style={[chipStyles.chip, { backgroundColor: theme.panelAlt }]}>
    {dot ? <View style={[chipStyles.dot, { backgroundColor: tone }]} /> : null}
    <Text style={[chipStyles.text, { color: tone }]}>{label}</Text>
  </View>;
}

function jobTone(theme: Palette, status: string) {
  if (status === "SUCCEEDED") return theme.success;
  if (status === "FAILED") return theme.danger;
  if (status === "RUNNING" || status === "LEASED") return theme.accent;
  if (status === "QUEUED") return theme.warning;
  return theme.muted;
}

export function StatusChip({ status, label }: { status: string; label: string }) {
  const { theme } = useAppearance();
  return <Chip color={jobTone(theme, status)} dot label={label} />;
}

export function Card({ children, style }: { children: ReactNode; style?: StyleProp<ViewStyle> }) {
  const { theme } = useAppearance();
  const styles = stylesFor(theme);
  return <View style={[styles.card, style]}>{children}</View>;
}

export function Field({
  label,
  value,
  onChangeText,
  secureTextEntry,
  autoComplete,
  keyboardType,
  textContentType,
  returnKeyType,
  onSubmitEditing,
  placeholder,
  autoFocus,
  multiline,
  hint,
  accessibilityHint,
}: {
  label: string;
  value: string;
  onChangeText: (value: string) => void;
  secureTextEntry?: boolean;
  multiline?: boolean;
  autoComplete?: TextInputProps["autoComplete"];
  keyboardType?: TextInputProps["keyboardType"];
  textContentType?: TextInputProps["textContentType"];
  returnKeyType?: TextInputProps["returnKeyType"];
  onSubmitEditing?: TextInputProps["onSubmitEditing"];
  placeholder?: string;
  autoFocus?: boolean;
  /** Persistent helper copy shown below the control, outside the input. */
  hint?: string;
  accessibilityHint?: string;
}) {
  const { theme, scale } = useAppearance();
  const styles = stylesFor(theme);
  const [passwordVisible, setPasswordVisible] = useState(false);
  return (
    <View style={styles.field}>
      <Text style={styles.label}>{label}</Text>
      <View>
        <TextInput
          accessibilityHint={accessibilityHint}
          accessibilityLabel={label}
          autoCapitalize="none"
          autoComplete={autoComplete}
          autoCorrect={false}
          autoFocus={autoFocus}
          keyboardType={keyboardType}
          multiline={multiline}
          onChangeText={onChangeText}
          onSubmitEditing={onSubmitEditing}
          placeholder={placeholder}
          placeholderTextColor={theme.muted}
          returnKeyType={returnKeyType}
          secureTextEntry={secureTextEntry && !passwordVisible}
          style={[styles.input, { fontSize: 16 * scale, lineHeight: 22 * scale }, multiline && styles.inputMultiline, secureTextEntry && { paddingRight: 64 }]}
          textContentType={textContentType}
          value={value}
        />
        {secureTextEntry ? <Pressable
          accessibilityRole="button"
          accessibilityLabel={passwordVisible ? `隐藏${label}` : `显示${label}`}
          onPress={() => setPasswordVisible(!passwordVisible)}
          style={styles.passwordToggle}
        >
          <Text style={styles.passwordToggleText}>{passwordVisible ? "隐藏" : "显示"}</Text>
        </Pressable> : null}
      </View>
      {hint ? <Text style={styles.fieldHint}>{hint}</Text> : null}
    </View>
  );
}

export function Button({
  label,
  accessibilityLabel,
  onPress,
  disabled,
  tone = "primary",
}: {
  label: string;
  accessibilityLabel?: string;
  onPress: () => void;
  disabled?: boolean;
  tone?: "primary" | "ghost";
}) {
  const { theme } = useAppearance();
  const styles = stylesFor(theme);
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={accessibilityLabel ?? label}
      accessibilityState={{ disabled: disabled === true, busy: false }}
      disabled={disabled}
      hitSlop={8}
      onPress={onPress}
      style={({ pressed }) => [
        styles.button,
        tone === "primary" ? styles.primary : styles.ghost,
        disabled && styles.buttonDisabled,
        pressed && styles.buttonPressed,
      ]}
    >
      <Text style={tone === "primary" ? styles.primaryText : styles.ghostText}>{label}</Text>
    </Pressable>
  );
}

export function Busy({ label }: { label: string }) {
  const { theme } = useAppearance();
  const styles = stylesFor(theme);
  return (
    <View accessibilityLabel={label} accessibilityLiveRegion="polite" accessibilityRole="progressbar" style={styles.busy}>
      <ActivityIndicator color={theme.accent} />
      <Text style={styles.muted}>{label}</Text>
    </View>
  );
}

export function Segmented<T extends string>({
  value,
  onChange,
  options,
}: {
  value: T;
  onChange: (value: T) => void;
  options: readonly { value: T; label: string }[];
}) {
  const { theme } = useAppearance();
  const styles = stylesFor(theme);
  return (
    <View accessibilityRole="tablist" style={styles.segmented}>
      {options.map((option) => {
        const selected = option.value === value;
        return (
          <Pressable
            accessibilityRole="tab"
            accessibilityState={{ selected }}
            key={option.value}
            onPress={() => onChange(option.value)}
            style={[styles.segment, selected && styles.segmentActive]}
          >
            <Text style={selected ? styles.segmentTextActive : styles.segmentText}>{option.label}</Text>
          </Pressable>
        );
      })}
    </View>
  );
}

const SECTION_TITLES: Record<AppearanceSectionId, string> = {
  mode: appearanceSection("mode")?.label ?? "外观模式",
  colors: appearanceSection("colors")?.label ?? "配色",
  layout: appearanceSection("layout")?.label ?? "字号与布局",
  logs: appearanceSection("logs")?.label ?? "运行日志",
  motion: appearanceSection("motion")?.label ?? "减少动态效果",
  reset: appearanceSection("reset")?.label ?? "恢复默认外观",
};

function AppearanceGroup({ title, onLayout, children }: {
  title: string;
  onLayout?: (event: LayoutChangeEvent) => void;
  children: ReactNode;
}) {
  const { theme } = useAppearance();
  return <View onLayout={onLayout} style={{ width: "100%", maxWidth: 560, alignSelf: "center", gap: spacing.md }}>
    <Text accessibilityRole="header" style={{ color: theme.fg, fontSize: 18, lineHeight: 24, fontWeight: "600" }}>{title}</Text>
    {children}
  </View>;
}

function ThemeSwatch({ palette, style }: { palette: Palette; style?: StyleProp<ViewStyle> }) {
  return <View style={[{
    backgroundColor: palette.bg,
    justifyContent: "space-between",
    padding: 6,
  }, style]}>
    <View style={{ gap: 4 }}>
      <View style={{ height: 4, width: "70%", borderRadius: 2, backgroundColor: palette.fg }} />
      <View style={{ height: 3, width: "46%", borderRadius: 2, backgroundColor: palette.muted }} />
    </View>
    <View style={{ width: 20, height: 10, borderRadius: 2, backgroundColor: palette.accent }} />
  </View>;
}

function ThemeChoice({ option, selected, light, dark, onPress }: {
  option: { value: "system" | "light" | "dark"; label: string };
  selected: boolean;
  light: Palette;
  dark: Palette;
  onPress: () => void;
}) {
  const { theme } = useAppearance();
  return <Pressable
    accessibilityRole="radio"
    accessibilityLabel={`外观模式：${option.label}`}
    accessibilityState={{ checked: selected }}
    onPress={onPress}
    style={{
      flex: 1,
      minWidth: 84,
      minHeight: 96,
      gap: 6,
      padding: 4,
      borderRadius: radii.md,
      borderWidth: selected ? 2 : 1,
      borderColor: selected ? theme.accent : theme.divider,
      backgroundColor: theme.panel,
    }}
  >
    <View
      importantForAccessibility="no"
      pointerEvents="none"
      style={{ flex: 1, flexDirection: "row", borderRadius: radii.sm, overflow: "hidden", borderWidth: 1, borderColor: theme.divider }}
    >
      {option.value === "system"
        ? <><ThemeSwatch palette={light} style={{ flex: 1 }} /><ThemeSwatch palette={dark} style={{ flex: 1 }} /></>
        : <ThemeSwatch palette={option.value === "light" ? light : dark} style={{ flex: 1 }} />}
    </View>
    <Text style={{ color: selected ? theme.fg : theme.muted, fontSize: 13, lineHeight: 18, fontWeight: selected ? "600" : "400", textAlign: "center" }}>{option.label}</Text>
  </Pressable>;
}

function PalettePreview({ label, palette }: { label: string; palette: Palette }) {
  return <View
    accessible
    accessibilityRole="image"
    accessibilityLabel={`${label}预览，背景 ${palette.bg}，文字 ${palette.fg}，主色 ${palette.accent}`}
    style={{
      flex: 1,
      minWidth: 140,
      gap: 8,
      padding: spacing.md,
      borderRadius: radii.md,
      borderWidth: 1,
      borderColor: palette.borderSoft,
      backgroundColor: palette.bg,
    }}
  >
    <View pointerEvents="none" style={{ gap: 6 }}>
      <View style={{ flexDirection: "row", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
        <NativeText allowFontScaling={false} style={{ color: palette.fg, fontSize: 13, lineHeight: 16, fontWeight: "600" }}>{label}</NativeText>
        <NativeText allowFontScaling={false} style={{ color: palette.muted, fontSize: 10, lineHeight: 14 }}>预览</NativeText>
      </View>
      <View style={{ height: 6, width: "68%", borderRadius: 3, backgroundColor: palette.fg }} />
      <View style={{ height: 5, width: "46%", borderRadius: 3, backgroundColor: palette.muted }} />
      <View style={{ flexDirection: "row", alignItems: "center", gap: 6, marginTop: 2 }}>
        <View style={{ width: 18, height: 10, borderRadius: 2, backgroundColor: palette.accent }} />
        <NativeText allowFontScaling={false} style={{ color: palette.accent, fontSize: 10, lineHeight: 14, fontWeight: "600" }}>主操作</NativeText>
      </View>
    </View>
  </View>;
}

function ColorwayChoices({ selection, onSelect }: { selection: ModeColors; onSelect: (value: Colorway) => void }) {
  const { theme } = useAppearance();
  return <View style={{ flexDirection: "row", flexWrap: "wrap", gap: spacing.md }}>
    {COLORWAY_OPTIONS.map((option) => {
      const selected = option.value === selection.colorway;
      return <Pressable
        key={option.value}
        accessibilityRole="radio"
        accessibilityLabel={`配色：${option.label}`}
        accessibilityState={{ checked: selected }}
        onPress={() => onSelect(option.value)}
        style={{ width: 68, alignItems: "center", gap: 6, paddingVertical: 4, minHeight: 48 }}
      >
        <View style={{
          width: 40,
          height: 40,
          borderRadius: radii.md,
          borderWidth: selected ? 2 : 1,
          borderColor: selected ? theme.accent : theme.borderSoft,
          backgroundColor: colorwayPrimary(option.value, selection.primary),
        }} />
        <Text numberOfLines={1} style={{ color: selected ? theme.fg : theme.muted, fontSize: 12, lineHeight: 16, fontWeight: selected ? "600" : "400" }}>{option.label}</Text>
      </Pressable>;
    })}
  </View>;
}

export function AppearanceScreen({ onBack, backLabel = "返回", section }: {
  onBack: () => void;
  backLabel?: string;
  section?: AppearanceSectionId;
}) {
  const { theme, dark, preference, display, saveError, density, setPreference, setDisplay, resetAppearance } = useAppearance();
  const target = section ? appearanceSection(section) : undefined;
  const [advancedOpen, setAdvancedOpen] = useState(target?.advanced === true);
  const [editMode, setEditMode] = useState<"light" | "dark">(dark ? "dark" : "light");
  const [scrollY, setScrollY] = useState<number | null>(null);
  const located = useRef(false);
  const rowPadding = density === "compact" ? 8 : 12;
  const activeMode: "light" | "dark" | null = display.splitColors ? editMode : null;
  const selection = useMemo<ModeColors>(() => activeMode === null
    ? { colorway: display.colorway, primary: display.primary, background: null, foreground: null }
    : modeColorsForDisplay(display, activeMode === "dark"), [activeMode, display]);
  const committedDraft = colorDraft(selection);
  const selectionKey = `${display.splitColors ? editMode : "unified"}|${selection.colorway}|${selection.primary}|${selection.background ?? ""}|${selection.foreground ?? ""}`;
  const [draft, setDraft] = useState<ColorDraft>(() => colorDraft(selection));
  const [colorError, setColorError] = useState("");
  useEffect(() => {
    setDraft(colorDraft(selection));
    setColorError("");
    // Re-seed only when the edited slot or its committed values change. Unrelated
    // preferences must not throw away an uncommitted colour draft.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectionKey]);
  const previousSection = useRef(section);
  useEffect(() => {
    if (previousSection.current === section) return;
    previousSection.current = section;
    located.current = false;
    setScrollY(null);
    if (target?.advanced) setAdvancedOpen(true);
  }, [section, target]);
  const lightPalette = useMemo(() => resolveDisplayPalette(display, false), [display]);
  const darkPalette = useMemo(() => resolveDisplayPalette(display, true), [display]);
  const parsed = parseColorDraft(draft, selection, activeMode);
  const draftPalette = (mode: "light" | "dark") => {
    const committed = mode === "dark" ? darkPalette : lightPalette;
    if (!("palette" in parsed)) return committed;
    if (!display.splitColors) return resolveModePalette(parsed.colors, mode === "dark") ?? committed;
    return mode === activeMode ? parsed.palette : committed;
  };
  const dirty = draft.primary !== committedDraft.primary
    || draft.background !== committedDraft.background
    || draft.foreground !== committedDraft.foreground;

  const updateSelection = (next: ModeColors) => {
    if (display.splitColors) {
      setDisplay({ modeColors: { ...display.modeColors, [editMode]: next } });
    } else {
      setDisplay({ colorway: next.colorway, primary: next.primary });
    }
  };
  const choosePreset = (colorway: Colorway) => {
    const next = { ...selection, colorway };
    if (!resolveModePalette(next, activeMode === "dark")) {
      setColorError(DISPLAY_COPY.lowContrast);
      return;
    }
    setColorError("");
    setDraft(colorDraft(next));
    updateSelection(next);
  };
  const updateDraft = (key: keyof ColorDraft, value: string) => {
    setDraft((current) => ({ ...current, [key]: value }));
    setColorError("");
  };
  const applyColors = () => {
    const result = parseColorDraft(draft, selection, activeMode);
    if ("error" in result) {
      setColorError(result.error);
      return;
    }
    setColorError("");
    updateSelection(result.colors);
  };
  const discardDraft = () => {
    setDraft(committedDraft);
    setColorError("");
  };
  const setSplit = (value: boolean) => {
    if (value) setEditMode(dark ? "dark" : "light");
    setDisplay({ splitColors: value });
  };
  const confirmReset = () => Alert.alert(SECTION_TITLES.reset, DISPLAY_COPY.reset, [
    { text: "取消", style: "cancel" },
    {
      text: "恢复默认",
      style: "destructive",
      onPress: () => {
        resetAppearance();
        setEditMode(dark ? "dark" : "light");
        setDraft(colorDraft({ colorway: DEFAULT_COLORWAY, primary: DEFAULT_PRIMARY, background: null, foreground: null }));
        setColorError("");
      },
    },
  ]);
  const locateTarget = (event: LayoutChangeEvent) => {
    if (located.current) return;
    located.current = true;
    setScrollY(event.nativeEvent.layout.y);
  };
  const targetLayout = (id: AppearanceSectionId) => section === id ? locateTarget : undefined;
  const muted = { color: theme.muted, fontSize: 14, lineHeight: 20 } as const;
  const sublabel = { color: theme.fg, fontSize: 14, lineHeight: 20, fontWeight: "600" } as const;
  return <Screen title="外观" scroll onBack={onBack} backLabel={backLabel} scrollToY={scrollY}>
    <Text style={muted}>仅此设备 · 外观不会同步到其他设备。</Text>
    {saveError ? <Text accessibilityLiveRegion="polite" accessibilityRole="alert" style={{ color: theme.danger, fontSize: 14, lineHeight: 20 }}>{saveError}</Text> : null}
    <AppearanceGroup title={SECTION_TITLES.mode} onLayout={targetLayout("mode")}>
      <View style={{ flexDirection: "row", gap: spacing.sm }}>
        {THEME_OPTIONS.map((option) => <ThemeChoice
          dark={darkPalette}
          key={option.value}
          light={lightPalette}
          onPress={() => setPreference(option.value)}
          option={option}
          selected={preference === option.value}
        />)}
      </View>
      <Text style={muted}>跟随系统会随设备明暗切换；缩略图展示实际浅色与深色配色。</Text>
    </AppearanceGroup>
    <AppearanceGroup title={SECTION_TITLES.colors} onLayout={targetLayout("colors")}>
      <View style={{ flexDirection: "row", alignItems: "center", gap: spacing.md, minHeight: 44 }}>
        <View style={{ flex: 1, gap: 2 }}>
          <Text style={sublabel}>{DISPLAY_COPY.split}</Text>
          <Text style={muted}>开启后分别编辑浅色与深色；切换编辑目标不会改变全局主题。</Text>
        </View>
        <Switch
          accessibilityLabel={DISPLAY_COPY.split}
          ios_backgroundColor={theme.border}
          onValueChange={setSplit}
          thumbColor={theme.onAccent}
          trackColor={{ false: theme.border, true: theme.accent }}
          value={display.splitColors}
        />
      </View>
      {display.splitColors ? <Segmented value={editMode} options={LIGHT_DARK_OPTIONS} onChange={setEditMode} /> : null}
      <Text style={muted}>{display.splitColors
        ? `正在编辑${editMode === "dark" ? "深色" : "浅色"}配色；切换编辑目标不会改变全局主题。`
        : "统一配色同时用于浅色和深色。"}</Text>
      <ColorwayChoices onSelect={choosePreset} selection={selection} />
      {display.splitColors || selection.colorway === "custom" ? <>
        <Field label="自定主色" value={draft.primary} onChangeText={(value) => updateDraft("primary", value)} placeholder="#1D4ED8" returnKeyType="next" />
        {display.splitColors ? <>
          <Field label="背景色" value={draft.background} onChangeText={(value) => updateDraft("background", value)} placeholder="留空跟随预设" returnKeyType="next" />
          <Field label="文字色" value={draft.foreground} onChangeText={(value) => updateDraft("foreground", value)} placeholder="留空跟随预设" returnKeyType="done" onSubmitEditing={applyColors} />
        </> : null}
        <Text style={muted}>输入 6 位十六进制颜色；背景和文字留空时跟随所选预设。有效草稿只更新预览，应用后才写入此设备。</Text>
        {colorError ? <ErrorText>{colorError}</ErrorText> : null}
        <View style={{ flexDirection: "row", flexWrap: "wrap", gap: spacing.md }}>
          <PalettePreview label="浅色" palette={draftPalette("light")} />
          <PalettePreview label="深色" palette={draftPalette("dark")} />
        </View>
        <View style={{ flexDirection: "row", flexWrap: "wrap", gap: spacing.sm }}>
          <Button label={DISPLAY_COPY.apply} onPress={applyColors} />
          {dirty ? <Button label="取消编辑" tone="ghost" onPress={discardDraft} /> : null}
          {display.splitColors ? <Button
            disabled={display.modeColors[editMode] === null}
            label={DISPLAY_COPY.inherit}
            onPress={() => {
              setDisplay({ modeColors: { ...display.modeColors, [editMode]: null } });
              setDraft(colorDraft({ colorway: display.colorway, primary: display.primary, background: null, foreground: null }));
              setColorError("");
            }}
            tone="ghost"
          /> : null}
        </View>
      </> : null}
    </AppearanceGroup>
    <AppearanceGroup title={SECTION_TITLES.layout} onLayout={targetLayout("layout")}>
      <Text style={sublabel}>界面字号</Text>
      <Segmented value={display.fontSize} options={FONT_SIZE_OPTIONS} onChange={(fontSize) => setDisplay({ fontSize })} />
      <Text style={sublabel}>布局密度</Text>
      <Segmented value={display.density} options={DENSITY_OPTIONS} onChange={(densityValue) => setDisplay({ density: densityValue })} />
      <Text style={muted}>密度只调整项目、设置和快捷操作列表的纵向留白；最小触控区保持 44。</Text>
      <Text style={sublabel}>面板效果</Text>
      <Segmented value={display.surface} options={PANEL_OPTIONS} onChange={(surface) => setDisplay({ surface })} />
    </AppearanceGroup>
    <View style={{ width: "100%", maxWidth: 560, alignSelf: "center" }}>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel="高级设置"
        accessibilityState={{ expanded: advancedOpen }}
        onPress={() => setAdvancedOpen((value) => !value)}
        style={{
          flexDirection: "row",
          alignItems: "center",
          gap: spacing.md,
          minHeight: 44,
          paddingVertical: rowPadding,
          paddingHorizontal: spacing.lg,
          borderWidth: 1,
          borderColor: theme.divider,
          borderRadius: radii.lg,
          backgroundColor: theme.panel,
        }}
      >
        <View style={{ flex: 1, gap: 2 }}>
          <Text style={{ color: theme.fg, fontSize: 16, lineHeight: 22, fontWeight: "600" }}>高级设置</Text>
          <Text style={muted}>运行日志、动效与恢复默认外观</Text>
        </View>
        <Text aria-hidden style={{ color: theme.muted, fontSize: 20, lineHeight: 24 }}>{advancedOpen ? "▴" : "▾"}</Text>
      </Pressable>
    </View>
    {advancedOpen ? <>
      <AppearanceGroup title={SECTION_TITLES.logs} onLayout={targetLayout("logs")}>
        <Text style={sublabel}>日志字号</Text>
        <Segmented value={display.logFontSize} options={LOG_FONT_SIZE_OPTIONS} onChange={(logFontSize) => setDisplay({ logFontSize })} />
        <Text style={sublabel}>日志字体</Text>
        <Segmented value={display.logFont} options={LOG_FONT_OPTIONS} onChange={(logFont) => setDisplay({ logFont })} />
        <Text style={muted}>只影响任务运行日志，不会再次缩放整个界面。</Text>
      </AppearanceGroup>
      <AppearanceGroup title={SECTION_TITLES.motion} onLayout={targetLayout("motion")}>
        <Segmented value={display.motion} options={MOTION_OPTIONS} onChange={(motion) => setDisplay({ motion })} />
        <Text style={muted}>系统开启减少动态效果时始终优先，应用选项只会进一步减弱。</Text>
      </AppearanceGroup>
      <AppearanceGroup title={SECTION_TITLES.reset} onLayout={targetLayout("reset")}>
        <Text style={muted}>{DISPLAY_COPY.reset}</Text>
        <Button label={SECTION_TITLES.reset} tone="ghost" onPress={confirmReset} />
      </AppearanceGroup>
    </> : null}
  </Screen>;
}

export function ErrorText({ children }: { children: ReactNode }) {
  const textStyles = useTextStyles();
  return (
    <Text accessibilityLiveRegion="polite" accessibilityRole="alert" style={textStyles.error}>
      {children}
    </Text>
  );
}

/** One sheet per palette identity; appearance providers memoize the palette. */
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
  header: { flexDirection: "row", alignItems: "center", gap: spacing.md, minHeight: 56, paddingHorizontal: spacing.lg },
  backButton: { minHeight: 44, minWidth: 44, flexDirection: "row", alignItems: "center", gap: 6, justifyContent: "center", paddingHorizontal: 2, flexShrink: 0 },
  backText: { color: theme.accent, fontSize: 16, lineHeight: 22, fontWeight: "600" },
  brand: { width: 32, height: 32, borderRadius: radii.md, flexShrink: 0 },
  stage: { flex: 1, backgroundColor: theme.bg },
  scroll: { flex: 1, backgroundColor: "transparent" },
  scrollContent: { flexGrow: 1, width: "100%", maxWidth: 1120, alignSelf: "center", padding: spacing.lg, gap: spacing.lg },
  screen: { flex: 1, width: "100%", maxWidth: 1120, alignSelf: "center", padding: spacing.lg, gap: spacing.lg },
  title: { flex: 1, minWidth: 0, color: theme.fg, fontSize: 24, fontWeight: "600", lineHeight: 30 },
  card: {
    backgroundColor: theme.panel,
    borderColor: theme.divider,
    borderWidth: 1,
    borderRadius: radii.lg,
    padding: spacing.lg,
    gap: spacing.md,
  },
  field: { gap: spacing.xs },
  label: { color: theme.muted, fontSize: 13, lineHeight: 18, fontWeight: "500" },
  fieldHint: { color: theme.muted, fontSize: 14, lineHeight: 20 },
  input: {
    backgroundColor: theme.panel,
    borderColor: theme.border,
    borderWidth: 1,
    borderRadius: radii.md,
    color: theme.fg,
    fontSize: 16,
    lineHeight: 22,
    minHeight: 48,
    paddingHorizontal: spacing.md,
    paddingVertical: 12,
  },
  inputMultiline: { minHeight: 108, paddingTop: 12, textAlignVertical: "top" },
  passwordToggle: { position: "absolute", right: 4, top: 2, minHeight: 44, minWidth: 52, alignItems: "center", justifyContent: "center" },
  passwordToggleText: { color: theme.accent, fontSize: 16, lineHeight: 22 },
  button: {
    borderRadius: radii.md,
    minHeight: 48,
    justifyContent: "center",
    alignItems: "center",
    paddingVertical: 12,
    paddingHorizontal: spacing.lg,
  },
  primary: { backgroundColor: theme.accent },
  ghost: { borderColor: theme.border, borderWidth: 1, backgroundColor: theme.panel },
  primaryText: { color: theme.onAccent, fontSize: 16, lineHeight: 22, fontWeight: "600" },
  ghostText: { color: theme.fg, fontSize: 16, lineHeight: 22, fontWeight: "600" },
  buttonDisabled: { opacity: 0.5 },
  buttonPressed: { opacity: 0.85 },
  muted: { color: theme.muted, fontSize: 14, lineHeight: 20 },
  busy: { flexDirection: "row", gap: 10, alignItems: "center", paddingVertical: spacing.md },
  segmented: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: spacing.xs,
    padding: 4,
    borderWidth: 1,
    borderColor: theme.divider,
    borderRadius: radii.md,
    backgroundColor: theme.panelAlt,
  },
  segment: {
    flexGrow: 1,
    flexBasis: 0,
    minWidth: 64,
    minHeight: 44,
    alignItems: "center",
    justifyContent: "center",
    paddingVertical: 10,
    paddingHorizontal: spacing.sm,
    borderWidth: 1,
    borderColor: "transparent",
    borderRadius: radii.sm,
  },
  segmentActive: { backgroundColor: theme.panel, borderColor: theme.borderSoft },
  segmentText: { color: theme.muted, fontSize: 14, lineHeight: 20, fontWeight: "500" },
  segmentTextActive: { color: theme.fg, fontSize: 14, lineHeight: 20, fontWeight: "600" },
}));

const textStylesFor = createStyleCache((theme: Palette) => StyleSheet.create({
  heading: { color: theme.fg, fontSize: 18, lineHeight: 24, fontWeight: "600" },
  body: { color: theme.fg, fontSize: 16, lineHeight: 22 },
  muted: { color: theme.muted, fontSize: 14, lineHeight: 20 },
  error: { color: theme.danger, fontSize: 13, lineHeight: 18 },
  numeric: { fontVariant: ["tabular-nums"] },
}));

export function useTextStyles() {
  const { theme } = useAppearance();
  return textStylesFor(theme);
}

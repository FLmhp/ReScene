import {
  COLORWAY_OPTIONS,
  DEFAULT_PRIMARY,
  THEME_OPTIONS,
  colorwayPrimary,
  normalizePrimary,
  resolvePalette,
  type DisplayPreferences,
  type Palette,
} from "@rescene/design-tokens";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  ActivityIndicator,
  Image,
  Pressable,
  ScrollView,
  StyleSheet,
  Text as NativeText,
  TextInput,
  View,
  type ScrollViewInstance,
  type StyleProp,
  type TextInputProps,
  type TextProps,
  type ViewStyle,
} from "react-native";

import { useAppearance } from "./appearance";
import { radii, spacing } from "./theme";

const FONT_SIZE_OPTIONS: { value: DisplayPreferences["fontSize"]; label: string }[] = [
  { value: "standard", label: "标准 100%" },
  { value: "large", label: "较大 115%" },
  { value: "extra-large", label: "特大 130%" },
];
const SURFACE_OPTIONS: { value: DisplayPreferences["surface"]; label: string }[] = [
  { value: "auto", label: "跟随设备" },
  { value: "solid", label: "实色" },
];

export function ScaledText({ style, ...props }: TextProps) {
  const { scale } = useAppearance();
  const flattened = StyleSheet.flatten(style);
  return <NativeText {...props} style={[style, { fontSize: (flattened?.fontSize ?? 14) * scale, ...(flattened?.lineHeight === undefined ? {} : { lineHeight: flattened.lineHeight * scale }) }]} />;
}
const Text = ScaledText;

export function Screen({
  children, title, scroll = false, footer, onBack, backLabel = "返回", navigation, toolbar, scrollReset,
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
}) {
  const { theme } = useAppearance();
  const styles = stylesFor(theme);
  const scroller = useRef<ScrollViewInstance>(null);
  useEffect(() => {
    if (scrollReset === undefined) return;
    scroller.current?.scrollTo({ y: 0, animated: false });
  }, [scrollReset]);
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
        ref={scroller}
        style={styles.scroll}
      >{children}</ScrollView> : <View style={styles.screen}>{children}</View>}
      {footer ? <ChromeSurface>{footer}</ChromeSurface> : null}
    </View>
  );
}

/** Flat application chrome: panel surface with 1px hairlines, never glass. */
function ChromeSurface({ children }: { children: ReactNode }) {
  const { theme } = useAppearance();
  return <View style={{
    backgroundColor: theme.panel,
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
}) {
  const { theme, scale } = useAppearance();
  const styles = stylesFor(theme);
  const [passwordVisible, setPasswordVisible] = useState(false);
  return (
    <View style={styles.field}>
      <Text style={styles.label}>{label}</Text>
      <View>
        <TextInput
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

export function AppearanceScreen({ onBack, backLabel = "返回" }: { onBack: () => void; backLabel?: string }) {
  const { theme, preference, display, saveError, setPreference, setDisplay, resetAppearance } = useAppearance();
  const [draft, setDraft] = useState(display.primary);
  const [invalid, setInvalid] = useState(false);
  useEffect(() => setDraft(display.primary), [display.primary]);
  const applyPrimary = () => {
    const primary = normalizePrimary(draft);
    if (!primary) { setInvalid(true); return; }
    setInvalid(false);
    setDraft(primary);
    setDisplay({ primary });
  };
  const preview = normalizePrimary(draft) ?? display.primary;
  const lightPreview = resolvePalette("custom", false, preview);
  const darkPreview = resolvePalette("custom", true, preview);
  const sectionTitle = { color: theme.fg, fontSize: 18, lineHeight: 24, fontWeight: "600" } as const;
  return <Screen title="外观" scroll onBack={onBack} backLabel={backLabel}>
    <View style={{ width: "100%", maxWidth: 560, alignSelf: "center", gap: spacing.xl }}>
      <Text style={{ color: theme.muted, fontSize: 14, lineHeight: 20 }}>仅此设备 · 外观不会同步到其他设备。</Text>
      {saveError ? <Text accessibilityLiveRegion="polite" accessibilityRole="alert" style={{ color: theme.danger, fontSize: 14, lineHeight: 20 }}>{saveError}</Text> : null}
      <View style={{ gap: spacing.sm }}>
        <Text accessibilityRole="header" style={sectionTitle}>外观主题</Text>
        <Segmented value={preference} options={THEME_OPTIONS} onChange={setPreference} />
      </View>
      <View style={{ gap: spacing.sm }}>
        <Text accessibilityRole="header" style={sectionTitle}>配色</Text>
        <View style={{ flexDirection: "row", flexWrap: "wrap", gap: spacing.md }}>
          {COLORWAY_OPTIONS.map((option) => {
            const selected = option.value === display.colorway;
            return <Pressable
              key={option.value}
              accessibilityRole="radio"
              accessibilityLabel={`配色：${option.label}`}
              accessibilityState={{ checked: selected }}
              onPress={() => setDisplay({ colorway: option.value })}
              style={{ width: 64, alignItems: "center", gap: 6, paddingVertical: 4, minHeight: 48 }}
            >
              <View style={{
                width: 40,
                height: 40,
                borderRadius: radii.md,
                borderWidth: selected ? 2 : 1,
                borderColor: selected ? theme.accent : theme.borderSoft,
                backgroundColor: colorwayPrimary(option.value, display.primary),
              }} />
              <Text numberOfLines={1} style={{ color: selected ? theme.fg : theme.muted, fontSize: 12, lineHeight: 16, fontWeight: selected ? "600" : "400" }}>{option.label}</Text>
            </Pressable>;
          })}
        </View>
      </View>
      {display.colorway === "custom" ? <View style={{ gap: spacing.sm }}>
        <Text accessibilityRole="header" style={sectionTitle}>主色调</Text>
        <Field label="HEX" value={draft} onChangeText={(value) => { setDraft(value); setInvalid(false); }} onSubmitEditing={applyPrimary} returnKeyType="done" />
        {invalid ? <ErrorText>请输入 6 位十六进制颜色，例如 #28536B。</ErrorText> : null}
        <View style={{ flexDirection: "row", alignItems: "center", gap: spacing.md }}>
          <View accessible accessibilityLabel={`主色预览 ${preview}`} style={{ width: 64, height: 64, borderRadius: radii.md, backgroundColor: preview, borderWidth: 1, borderColor: theme.border }} />
          <View style={{ gap: 2 }}>
            <Text style={{ color: theme.fg, fontSize: 16, lineHeight: 22, fontWeight: "600" }}>{display.primary}</Text>
            {preview !== display.primary ? <Text style={{ color: theme.muted, fontSize: 13, lineHeight: 18 }}>预览 {preview}</Text> : null}
          </View>
        </View>
        <Button label="应用主色" onPress={applyPrimary} />
        <View style={{ gap: spacing.sm }}>
          {[{ label: "浅色", palette: lightPreview }, { label: "深色", palette: darkPreview }].map(({ label, palette }) => <View key={label} style={{ gap: 6 }}>
            <Text style={{ color: theme.fg, fontSize: 14, lineHeight: 20 }}>{label}</Text>
            <View
              accessible
              accessibilityLabel={`${label}预览`}
              style={{
                flexDirection: "row",
                alignItems: "center",
                gap: 8,
                height: 56,
                paddingHorizontal: 8,
                borderRadius: radii.md,
                borderWidth: 1,
                borderColor: palette.borderSoft,
                backgroundColor: palette.bg,
              }}
            >
              <View style={{ flex: 1, height: 32, borderRadius: radii.sm, backgroundColor: palette.panel, borderWidth: 1, borderColor: palette.divider }}>
                <View style={{ margin: 6, width: "40%", height: 6, borderRadius: 3, backgroundColor: palette.muted }} />
              </View>
              <View style={{ width: 40, height: 20, borderRadius: radii.sm, backgroundColor: palette.accent }} />
            </View>
          </View>)}
        </View>
      </View> : null}
      <View style={{ gap: spacing.sm }}>
        <Text accessibilityRole="header" style={sectionTitle}>字体大小</Text>
        <Segmented value={display.fontSize} options={FONT_SIZE_OPTIONS} onChange={(fontSize) => setDisplay({ fontSize })} />
      </View>
      <View style={{ gap: spacing.sm }}>
        <Text accessibilityRole="header" style={sectionTitle}>面板效果</Text>
        <Segmented value={display.surface} options={SURFACE_OPTIONS} onChange={(surface) => setDisplay({ surface })} />
      </View>
      <Button label="恢复默认外观" tone="ghost" onPress={() => { resetAppearance(); setDraft(DEFAULT_PRIMARY); setInvalid(false); }} />
    </View>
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

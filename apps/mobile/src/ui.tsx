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
import { HYSTERESIS_PX, PRESS, SPRING, toReanimatedSpring } from "@rescene/design-tokens";
import { BlurView } from "expo-blur";
import {
  createContext, useCallback, useContext, useEffect, useMemo, useRef, useState,
  type ComponentRef, type ReactNode, type Ref,
} from "react";
import {
  AccessibilityInfo,
  ActivityIndicator,
  findNodeHandle,
  Image,
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Switch,
  Text as NativeText,
  TextInput,
  useWindowDimensions,
  View,
  type LayoutChangeEvent,
  type NativeScrollEvent,
  type NativeSyntheticEvent,
  type PressableProps,
  type ScrollViewInstance,
  type StyleProp,
  type TextInputProps,
  type TextProps,
  type ViewStyle,
} from "react-native";
import { GestureDetector, GestureHandlerRootView, usePanGesture } from "react-native-gesture-handler";
import Animated, {
  cancelAnimation, useAnimatedStyle, useSharedValue, withSpring, withTiming,
} from "react-native-reanimated";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { scheduleOnRN } from "react-native-worklets";

import { useAppearance } from "./appearance";
import { projectOnUI, rubberbandOnUI, springTo, useReducedMotion } from "./motion";
import { radii, spacing } from "./theme";

const SETTLE = toReanimatedSpring(SPRING.settle);
const SHEET = toReanimatedSpring(SPRING.sheet);

const LIGHT_DARK_OPTIONS = [{ value: "light", label: "浅色" }, { value: "dark", label: "深色" }] as const;

export function ScaledText({ style, ...props }: TextProps) {
  const { scale } = useAppearance();
  const flattened = StyleSheet.flatten(style);
  const size = flattened?.fontSize ?? 14;
  const weight = flattened?.fontWeight;
  const bold = weight === "bold"
    || (typeof weight === "number" && weight >= 600)
    || (typeof weight === "string" && Number.parseInt(weight, 10) >= 600);
  // Chinese copy keeps only the subtle negative tracking of large headings.
  const tracking = flattened?.letterSpacing ?? (bold ? -0.01 * size : 0);
  return <NativeText {...props} style={[style, {
    fontSize: size * scale,
    letterSpacing: tracking,
    ...(flattened?.lineHeight === undefined ? {} : { lineHeight: flattened.lineHeight * scale }),
  }]} />;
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
  children, title, description, scroll = false, footer, onBack, backLabel = "返回", navigation, toolbar, scrollReset, scrollToY,
  refreshing, onRefresh, onScroll,
}: {
  children: ReactNode;
  title: string;
  /** One line of supporting copy under the page title, like a shadcn dashboard page. */
  description?: string;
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
      <View style={styles.titleBlock}>
        <Text accessibilityRole="header" numberOfLines={1} style={styles.title}>{title}</Text>
        {description ? <Text numberOfLines={2} style={styles.description}>{description}</Text> : null}
      </View>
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
      {footer ? <ChromeSurface footer>{footer}</ChromeSurface> : null}
    </View>
  );
}

/**
 * Tinted surface with a bright top edge; solid when the user asks for it.
 * iOS blurs what is behind it, Android draws the tint alone.
 */
export function AcrylicSurface({ children, style, edge = false }: {
  children: ReactNode;
  style?: StyleProp<ViewStyle>;
  edge?: boolean;
}) {
  const { theme, dark, display } = useAppearance();
  const highContrast = useHighTextContrast();
  const reduceTransparency = useReduceTransparency();
  const solid = highContrast || reduceTransparency || display.surface === "solid";
  const blurred = !solid && Platform.OS === "ios";
  return <View style={[
    {
      backgroundColor: solid ? theme.panel : blurred ? undefined : theme.panelAlt,
      borderColor: theme.border,
    },
    solid && (edge ? null : { borderWidth: 1 }),
    edge && { borderTopWidth: 1 },
    blurred && { overflow: "hidden" },
    style,
  ]}>
    {blurred ? <>
      <BlurView
        intensity={20}
        pointerEvents="none"
        style={StyleSheet.absoluteFill}
        tint={dark ? "dark" : "light"}
      />
      <View
        pointerEvents="none"
        style={[StyleSheet.absoluteFill, { backgroundColor: theme.panel, opacity: dark ? 0.6 : 0.72 }]}
      />
    </> : null}
    {children}
  </View>;
}

/** iOS reduce-transparency; Android reports false. */
function useReduceTransparency(): boolean {
  const [enabled, setEnabled] = useState(false);
  useEffect(() => {
    if (Platform.OS !== "ios") return;
    let mounted = true;
    const subscription = AccessibilityInfo.addEventListener("reduceTransparencyChanged", (value) => {
      if (mounted) setEnabled(value);
    });
    void AccessibilityInfo.isReduceTransparencyEnabled()
      .then((value) => { if (mounted) setEnabled(value); })
      .catch(() => undefined);
    return () => {
      mounted = false;
      subscription.remove();
    };
  }, []);
  return enabled;
}

/** Android's high-text-contrast setting; iOS reports false. */
function useHighTextContrast(): boolean {
  const [enabled, setEnabled] = useState(false);
  useEffect(() => {
    let mounted = true;
    const subscription = AccessibilityInfo.addEventListener("highTextContrastChanged", (value) => {
      if (mounted) setEnabled(value);
    });
    void AccessibilityInfo.isHighTextContrastEnabled()
      .then((value) => { if (mounted) setEnabled(value); })
      .catch(() => undefined);
    return () => {
      mounted = false;
      subscription.remove();
    };
  }, []);
  return enabled;
}

/** Flat application chrome: one material layer, never glass on glass. */
function ChromeSurface({ children, footer = false }: { children: ReactNode; footer?: boolean }) {
  return <AcrylicSurface
    style={{
      borderTopWidth: footer ? 1 : 0,
      borderBottomWidth: footer ? 0 : 1,
    }}
  >{children}</AcrylicSurface>;
}

const badgeStyles = StyleSheet.create({
  badge: {
    alignSelf: "flex-start",
    alignItems: "center",
    borderRadius: radii.full,
    borderWidth: 1,
    flexDirection: "row",
    gap: 6,
    minHeight: 22,
    paddingHorizontal: 8,
    paddingVertical: 2,
  },
  dot: { width: 6, height: 6, borderRadius: 3 },
  text: { fontSize: 12, lineHeight: 16, fontWeight: "500" },
});

export type BadgeVariant = "default" | "secondary" | "outline" | "destructive" | "success" | "warning";

/**
 * shadcn badge: 22 high, full radius, 12/500. A text variant always accompanies
 * colour, so status is never conveyed by hue alone.
 */
export function Badge({
  label, variant = "secondary", dot = false, tone,
}: {
  label: string;
  variant?: BadgeVariant;
  dot?: boolean;
  /** Explicit foreground (also paints the dot); defaults to the variant colour. */
  tone?: string;
}) {
  const { theme } = useAppearance();
  const variants: Record<BadgeVariant, { background: string; border: string; text: string }> = {
    default: { background: theme.accent, border: theme.accent, text: theme.onAccent },
    secondary: { background: theme.bgDeep, border: theme.divider, text: theme.fg },
    outline: { background: "transparent", border: theme.border, text: theme.fg },
    destructive: { background: theme.danger, border: theme.danger, text: theme.bg },
    success: { background: theme.bgDeep, border: theme.divider, text: theme.success },
    warning: { background: theme.bgDeep, border: theme.divider, text: theme.warning },
  };
  const palette = variants[variant];
  const foreground = tone ?? palette.text;
  return <View style={[badgeStyles.badge, { backgroundColor: palette.background, borderColor: palette.border }]}>
    {dot ? <View style={[badgeStyles.dot, { backgroundColor: foreground }]} /> : null}
    <Text numberOfLines={1} style={[badgeStyles.text, { color: foreground }]}>{label}</Text>
  </View>;
}

export function Chip({ label, color, dot = false }: { label: string; color?: string; dot?: boolean }) {
  return <Badge label={label} tone={color} dot={dot} variant="secondary" />;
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
  return <Badge
    dot
    label={label}
    tone={jobTone(theme, status)}
    variant={status === "FAILED" ? "outline" : "secondary"}
  />;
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
  variant,
  labelAction,
  inputRef,
  submitBehavior,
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
  /** Auth-only compact form treatment; existing screens keep the default look. */
  variant?: "auth";
  /** Optional control aligned with the label, such as a password recovery link. */
  labelAction?: ReactNode;
  inputRef?: Ref<ComponentRef<typeof TextInput>>;
  submitBehavior?: TextInputProps["submitBehavior"];
}) {
  const { theme, scale } = useAppearance();
  const styles = stylesFor(theme);
  const [passwordVisible, setPasswordVisible] = useState(false);
  const [inputFocused, setInputFocused] = useState(false);
  const auth = variant === "auth";
  return (
    <View style={[styles.field, auth && styles.fieldAuth]}>
      {auth ? (
        <View style={styles.labelRow}>
          <Text style={styles.labelAuth}>{label}</Text>
          {labelAction}
        </View>
      ) : <Text style={styles.label}>{label}</Text>}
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
          onBlur={() => setInputFocused(false)}
          onChangeText={onChangeText}
          onFocus={() => setInputFocused(true)}
          onSubmitEditing={onSubmitEditing}
          placeholder={placeholder}
          placeholderTextColor={theme.muted}
          ref={inputRef}
          returnKeyType={returnKeyType}
          secureTextEntry={secureTextEntry && !passwordVisible}
          style={[
            styles.input,
            auth && styles.inputAuth,
            { fontSize: (auth ? 14 : 16) * scale, lineHeight: (auth ? 20 : 22) * scale },
            inputFocused && styles.inputFocused,
            multiline && styles.inputMultiline,
            secureTextEntry && { paddingRight: 64 },
          ]}
          submitBehavior={submitBehavior}
          textContentType={textContentType}
          value={value}
        />
        {secureTextEntry ? <Pressable
          accessibilityRole="button"
          accessibilityLabel={passwordVisible ? `隐藏${label}` : `显示${label}`}
          onPress={() => setPasswordVisible(!passwordVisible)}
          style={[styles.passwordToggle, auth && styles.passwordToggleAuth]}
        >
          <EyeIcon color={theme.muted} off={passwordVisible} />
        </Pressable> : null}
      </View>
      {hint ? <Text style={styles.fieldHint}>{hint}</Text> : null}
    </View>
  );
}

/** Pointed eye: a square with two opposite rounded corners, turned 45 degrees; no icon or SVG dependency. */
function EyeIcon({ color, off }: { color: string; off: boolean }) {
  return (
    <View accessibilityElementsHidden importantForAccessibility="no-hide-descendants" style={{ width: 24, height: 24, alignItems: "center", justifyContent: "center" }}>
      <View style={{ width: 16, height: 16, borderWidth: 1.75, borderColor: color, borderTopLeftRadius: 16, borderBottomRightRadius: 16, transform: [{ rotate: "45deg" }] }} />
      <View style={{ position: "absolute", width: 6, height: 6, borderRadius: 3, borderWidth: 1.75, borderColor: color }} />
      {off ? <View style={{ position: "absolute", width: 24, height: 1.75, backgroundColor: color, transform: [{ rotate: "45deg" }] }} /> : null}
    </View>
  );
}

const AnimatedPressable = Animated.createAnimatedComponent(Pressable);

type PressableScaleProps = Omit<PressableProps, "style" | "children"> & {
  style?: StyleProp<ViewStyle>;
  children?: ReactNode;
};

/**
 * Press feedback on pointer-down: a 100 ms scale on capable devices, an
 * opacity dim under reduced motion. The wrapper keeps all Pressable props.
 */
export function PressableScale({ style, children, onPressIn, onPressOut, disabled, ...props }: PressableScaleProps) {
  const reduced = useReducedMotion();
  const pressed = useSharedValue(0);
  const animatedStyle = useAnimatedStyle(() => ({
    opacity: reduced ? 1 - 0.2 * pressed.value : 1,
    transform: [{ scale: reduced ? 1 : 1 - (1 - PRESS.scale) * pressed.value }],
  }));
  const handlePressIn: PressableProps["onPressIn"] = (event) => {
    pressed.value = withTiming(1, { duration: PRESS.durationMs });
    onPressIn?.(event);
  };
  const handlePressOut: PressableProps["onPressOut"] = (event) => {
    pressed.value = withTiming(0, { duration: PRESS.durationMs });
    onPressOut?.(event);
  };
  return <AnimatedPressable
    {...props}
    disabled={disabled}
    onPressIn={handlePressIn}
    onPressOut={handlePressOut}
    style={[style, animatedStyle]}
  >{children}</AnimatedPressable>;
}

export type ButtonVariant = "default" | "secondary" | "outline" | "ghost" | "destructive" | "danger-outline";

export function Button({
  label,
  accessibilityLabel,
  onPress,
  disabled,
  busy = false,
  tone = "primary",
  variant,
  compact = false,
}: {
  label: string;
  accessibilityLabel?: string;
  onPress: () => void;
  disabled?: boolean;
  /** Shows an inline spinner and blocks presses while an action is in flight. */
  busy?: boolean;
  tone?: "primary" | "ghost";
  /** shadcn button variant; legacy `tone` maps to default/outline. `auth` keeps the compact login form. */
  variant?: ButtonVariant | "auth";
  /** Drops horizontal padding so a single-glyph label fits a 44dp wide slot. */
  compact?: boolean;
}) {
  const { theme } = useAppearance();
  const styles = stylesFor(theme);
  const auth = variant === "auth";
  const appearance: ButtonVariant = variant && variant !== "auth"
    ? variant
    : tone === "ghost" ? "outline" : "default";
  const blocked = disabled === true || busy;
  const appearanceStyle = appearance === "default" ? styles.primary
    : appearance === "secondary" ? styles.secondary
      : appearance === "destructive" ? styles.destructive
        : appearance === "danger-outline" ? styles.dangerOutline
          : appearance === "ghost" ? styles.ghost
            : styles.outline;
  const textStyle = appearance === "default" ? styles.primaryText
    : appearance === "destructive" ? styles.destructiveText
      : appearance === "danger-outline" ? styles.dangerText
        : styles.outlineText;
  return (
    <PressableScale
      accessibilityRole="button"
      accessibilityLabel={accessibilityLabel ?? label}
      accessibilityState={{ disabled: blocked, busy }}
      disabled={blocked}
      hitSlop={8}
      onPress={onPress}
      style={[
        styles.button,
        auth && styles.buttonAuth,
        appearanceStyle,
        auth && appearance === "outline" && styles.ghostAuth,
        blocked && styles.buttonDisabled,
        compact && styles.buttonCompact,
      ]}
    >
      {busy ? <ActivityIndicator color={appearance === "default" || appearance === "destructive" ? theme.onAccent : appearance === "danger-outline" ? theme.danger : theme.fg} size="small" /> : null}
      <Text style={[
        textStyle,
        auth && styles.buttonTextAuth,
        compact && styles.buttonTextCompact,
      ]}>{label}</Text>
    </PressableScale>
  );
}

/** Centered empty/error state: one sentence plus at most one primary action. */
export function EmptyState({ title, description, actionLabel, onAction }: {
  title: string;
  description?: string;
  actionLabel?: string;
  onAction?: () => void;
}) {
  const { theme } = useAppearance();
  return <View style={{ alignItems: "center", gap: spacing.sm, paddingHorizontal: spacing.lg, paddingVertical: spacing["2xl"] }}>
    <View style={{
      alignItems: "center",
      borderColor: theme.border,
      borderRadius: radii.full,
      borderWidth: 1,
      height: 40,
      justifyContent: "center",
      width: 40,
    }}>
      <View style={{ backgroundColor: theme.muted, borderRadius: 2, height: 2, width: 16 }} />
      <View style={{ backgroundColor: theme.muted, borderRadius: 2, height: 2, marginTop: 4, width: 10 }} />
    </View>
    <Text style={{ color: theme.fg, fontSize: 16, fontWeight: "600", lineHeight: 22, textAlign: "center" }}>{title}</Text>
    {description ? <Text style={{ color: theme.muted, fontSize: 14, lineHeight: 21, textAlign: "center" }}>{description}</Text> : null}
    {actionLabel && onAction ? <View style={{ marginTop: spacing.sm, minWidth: 160 }}>
      <Button label={actionLabel} onPress={onAction} />
    </View> : null}
  </View>;
}

/**
 * Bottom sheet for secondary dialogs (admin confirmations, option pickers).
 * A native Modal keeps the Android back button working; the grab handle owns
 * the pan so scrollable content underneath stays untouched.
 */
export function Sheet({ visible, title, onClose, children, footer }: {
  visible: boolean;
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
}) {
  const { theme } = useAppearance();
  const reduced = useReducedMotion();
  const insets = useSafeAreaInsets();
  const { height: windowHeight } = useWindowDimensions();
  const [mounted, setMounted] = useState(visible);
  const [sheetHeight, setSheetHeight] = useState(0);
  const fallbackHeight = Math.round(windowHeight);
  const height = sheetHeight || fallbackHeight;
  const heightRef = useRef(height);
  heightRef.current = height;
  const heightValue = useSharedValue(height);
  heightValue.value = height;
  const translateY = useSharedValue(height);
  const dragStart = useSharedValue(0);
  const backdrop = useSharedValue(0);
  const closing = useRef(false);
  const closeTimer = useRef<number | null>(null);

  const animateClose = useCallback((notify: boolean) => {
    if (closing.current) return;
    closing.current = true;
    cancelAnimation(translateY);
    const delay = reduced ? 160 : SHEET.duration + 100;
    if (reduced) {
      translateY.value = heightRef.current;
      backdrop.value = withTiming(0, { duration: 150 });
    } else {
      translateY.value = withSpring(heightRef.current, { ...SHEET });
      backdrop.value = withTiming(0, { duration: 180 });
    }
    closeTimer.current = setTimeout(() => {
      closeTimer.current = null;
      setMounted(false);
      if (notify) onClose();
    }, delay);
  }, [backdrop, onClose, reduced, translateY]);

  useEffect(() => {
    if (!visible) {
      if (mounted && !closing.current) animateClose(false);
      return;
    }
    closing.current = false;
    clearTimeout(closeTimer.current ?? undefined);
    setMounted(true);
    cancelAnimation(translateY);
    if (reduced) {
      translateY.value = 0;
      backdrop.value = withTiming(1, { duration: 150 });
    } else {
      translateY.value = heightRef.current;
      translateY.value = withSpring(0, { ...SETTLE });
      backdrop.value = withTiming(1, { duration: 200 });
    }
    // Height changes after measuring must not restart the entrance.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible, reduced]);

  useEffect(() => () => {
    clearTimeout(closeTimer.current ?? undefined);
  }, []);

  const closeFromGesture = useCallback(() => animateClose(true), [animateClose]);

  const dismiss = usePanGesture({
    enabled: visible && mounted,
    activeOffsetY: [-HYSTERESIS_PX, HYSTERESIS_PX],
    onBegin: () => {
      "worklet";
      cancelAnimation(translateY);
      dragStart.value = translateY.value;
    },
    onUpdate: (event) => {
      "worklet";
      const raw = dragStart.value + event.translationY;
      translateY.value = raw < 0 ? -rubberbandOnUI(-raw, heightValue.value) : raw;
    },
    onDeactivate: (event) => {
      "worklet";
      const distance = translateY.value < 0 ? 0 : translateY.value;
      const projected = distance + Math.max(0, projectOnUI(event.velocityY));
      if (projected > heightValue.value / 2) {
        translateY.value = withSpring(heightValue.value, { ...SHEET });
        scheduleOnRN(closeFromGesture);
      } else {
        springTo(translateY, 0, "sheet", event.velocityY, false, true);
      }
    },
    onFinalize: (event) => {
      "worklet";
      if (event.canceled) springTo(translateY, 0, "sheet", 0, false, true);
    },
  });

  const sheetStyle = useAnimatedStyle(() => ({ transform: [{ translateY: translateY.value }] }));
  const backdropStyle = useAnimatedStyle(() => ({ opacity: backdrop.value }));

  if (!mounted) return null;
  return <Modal
    animationType="none"
    onRequestClose={() => animateClose(true)}
    statusBarTranslucent
    transparent
    visible
  >
    <GestureHandlerRootView style={{ flex: 1 }}>
    <KeyboardAvoidingView behavior={Platform.OS === "ios" ? "padding" : undefined} style={{ flex: 1, justifyContent: "flex-end" }}>
      <Animated.View style={[StyleSheet.absoluteFill, { backgroundColor: theme.overlay }, backdropStyle]}>
        <Pressable accessibilityLabel={`关闭${title}`} accessibilityRole="button" onPress={() => animateClose(true)} style={StyleSheet.absoluteFill} />
      </Animated.View>
      <Animated.View
        onLayout={(event) => {
          const next = Math.round(event.nativeEvent.layout.height);
          setSheetHeight((current) => current === next ? current : next);
        }}
        style={sheetStyle}
      >
        <AcrylicSurface
          edge
          style={{
            borderTopLeftRadius: radii.lg,
            borderTopRightRadius: radii.lg,
            maxHeight: Math.round(windowHeight * 0.88),
            overflow: "hidden",
            paddingBottom: spacing.lg + insets.bottom,
          }}
        >
          <View accessibilityViewIsModal style={{ flexShrink: 1 }}>
            <GestureDetector gesture={dismiss}>
              <View accessibilityElementsHidden importantForAccessibility="no-hide-descendants" style={{ alignItems: "center", justifyContent: "center", minHeight: 44, paddingTop: spacing.sm }}>
                <View style={{ backgroundColor: theme.border, borderRadius: radii.full, height: 4, width: 36 }} />
              </View>
            </GestureDetector>
            <View style={{
              alignItems: "center",
              flexDirection: "row",
              gap: spacing.md,
              minHeight: 52,
              paddingHorizontal: spacing.lg,
            }}>
              <Text accessibilityRole="header" style={{ color: theme.fg, flex: 1, fontSize: 18, fontWeight: "600", letterSpacing: -0.18, lineHeight: 22 }}>{title}</Text>
              <Pressable accessibilityLabel="关闭" accessibilityRole="button" hitSlop={8} onPress={() => animateClose(true)} style={{ alignItems: "center", justifyContent: "center", minHeight: 44, minWidth: 44 }}>
                <Text style={{ color: theme.accent, fontSize: 14, fontWeight: "600", lineHeight: 20 }}>关闭</Text>
              </Pressable>
            </View>
            <ScrollView
              contentContainerStyle={{ gap: spacing.lg, paddingBottom: spacing.sm, paddingHorizontal: spacing.lg }}
              keyboardShouldPersistTaps="handled"
              style={{ flexGrow: 0, flexShrink: 1 }}
            >
              {children}
            </ScrollView>
            {footer ? <View style={{ paddingHorizontal: spacing.lg, paddingTop: spacing.md }}>{footer}</View> : null}
          </View>
        </AcrylicSurface>
      </Animated.View>
    </KeyboardAvoidingView>
    </GestureHandlerRootView>
  </Modal>;
}

export type ConfirmRequest = {
  title: string;
  message?: string;
  consequences?: string[];
  confirmLabel: string;
  cancelLabel?: string;
  destructive?: boolean;
};

type NormalizedConfirmRequest = ConfirmRequest & { cancelLabel: string };
type PendingConfirmation = { id: number; request: NormalizedConfirmRequest; resolve: (confirmed: boolean) => void };

const ConfirmContext = createContext<(request: ConfirmRequest) => Promise<boolean>>(
  () => Promise.resolve(false),
);

/** Ask for confirmation with the shared sheet; resolves false on cancel/Esc/back. */
export function useConfirm() {
  return useContext(ConfirmContext);
}

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [current, setCurrent] = useState<PendingConfirmation | null>(null);
  const active = useRef<PendingConfirmation | null>(null);
  const queue = useRef<PendingConfirmation[]>([]);
  const lastRequest = useRef<PendingConfirmation | null>(null);
  const requestId = useRef(0);
  const cancelRef = useRef<ComponentRef<typeof Pressable>>(null);

  const confirm = useCallback((request: ConfirmRequest) => new Promise<boolean>((resolve) => {
    const item: PendingConfirmation = {
      id: requestId.current++,
      request: { ...request, cancelLabel: request.cancelLabel ?? "取消" },
      resolve,
    };
    if (active.current) {
      queue.current.push(item);
      return;
    }
    active.current = item;
    lastRequest.current = item;
    setCurrent(item);
  }), []);

  const finish = useCallback((confirmed: boolean) => {
    const item = active.current;
    if (!item) return;
    active.current = null;
    item.resolve(confirmed);
    const next = queue.current.shift() ?? null;
    active.current = next;
    if (next) lastRequest.current = next;
    setCurrent(next);
  }, []);

  useEffect(() => {
    if (!current) return;
    const timer = setTimeout(() => {
      if (cancelRef.current == null) return;
      const tag = findNodeHandle(cancelRef.current);
      if (tag != null) AccessibilityInfo.setAccessibilityFocus(tag);
    }, 260);
    return () => clearTimeout(timer);
  }, [current]);

  const { theme } = useAppearance();
  const textStyles = useTextStyles();
  // Keep rendering the request that is still sliding out after `current`
  // cleared, and remount the sheet per request so a queued confirmation always
  // gets a fresh open instead of inheriting a closed sheet.
  const shown = current?.request ?? lastRequest.current?.request;
  return <ConfirmContext.Provider value={confirm}>
    {children}
    <Sheet
      key={current?.id ?? lastRequest.current?.id ?? "idle"}
      footer={<View style={{ flexDirection: "row", gap: spacing.sm }}>
        <View style={{ flex: 1 }}>
          <Pressable
            accessibilityLabel={shown?.cancelLabel ?? "取消"}
            accessibilityRole="button"
            onPress={() => finish(false)}
            ref={cancelRef}
            style={{
              alignItems: "center",
              borderColor: theme.border,
              borderRadius: radii.sm,
              borderWidth: 1,
              justifyContent: "center",
              minHeight: 44,
              paddingHorizontal: spacing.lg,
              paddingVertical: spacing.sm,
            }}
          >
            <Text style={{ color: theme.fg, fontSize: 14, fontWeight: "600", lineHeight: 20, textAlign: "center" }}>
              {shown?.cancelLabel ?? "取消"}
            </Text>
          </Pressable>
        </View>
        <View style={{ flex: 1 }}>
          <Button
            label={shown?.confirmLabel ?? "确认"}
            onPress={() => finish(true)}
            variant={shown?.destructive ? "danger-outline" : "default"}
          />
        </View>
      </View>}
      onClose={() => finish(false)}
      title={shown?.title ?? ""}
      visible={current !== null}
    >
      {shown?.message ? <Text style={textStyles.body}>{shown.message}</Text> : null}
      {shown?.consequences?.length ? <View style={{ gap: spacing.xs }}>
        {shown.consequences.map((line, index) => <Text key={index} style={textStyles.muted}>• {line}</Text>)}
      </View> : null}
    </Sheet>
  </ConfirmContext.Provider>;
}

export type TabBarItem = { value: string; label: string; badge?: number };

/**
 * Label-first root tab bar: exactly three destinations, 44+ logical pixels
 * each. The safe-area inset is owned by the surrounding frame, so the bar
 * itself only contributes its 56 px row.
 */
export function TabBar({ value, items, onChange }: {
  value: string | null;
  items: readonly TabBarItem[];
  onChange: (value: string) => void;
}) {
  const { theme } = useAppearance();
  const insets = useSafeAreaInsets();
  return <AcrylicSurface
    edge
    style={{
      flexDirection: "row",
      marginBottom: -insets.bottom,
      minHeight: 56 + insets.bottom,
      paddingBottom: insets.bottom,
    }}
  >
    {items.map((item) => {
      const selected = item.value === value;
      const badge = item.badge && item.badge > 0 ? item.badge : null;
      const visibleLabel = badge ? `${item.label}（${badge > 99 ? "99+" : badge}）` : item.label;
      return <PressableScale
        accessibilityLabel={badge ? `${item.label}，${badge > 99 ? "99+" : badge} 条未读` : item.label}
        accessibilityRole="tab"
        accessibilityState={{ selected }}
        key={item.value}
        onPress={() => onChange(item.value)}
        style={{ alignItems: "center", flex: 1, justifyContent: "center", minHeight: 44, paddingHorizontal: 6, paddingVertical: spacing.sm }}
      >
        {selected ? <View style={{ backgroundColor: theme.accent, borderRadius: radii.full, height: 2, position: "absolute", top: 0, width: 28 }} /> : null}
        <Text numberOfLines={1} style={{
          color: selected ? theme.fg : theme.muted,
          fontSize: 12,
          fontWeight: selected ? "600" : "500",
          lineHeight: 16,
          textAlign: "center",
        }}>{visibleLabel}</Text>
      </PressableScale>;
    })}
  </AcrylicSurface>;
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
  const [positions, setPositions] = useState<{ x: number; width: number }[]>([]);
  const selectedIndex = options.findIndex((option) => option.value === value);
  const indicatorX = useSharedValue(0);
  const indicatorWidth = useSharedValue(0);

  useEffect(() => {
    const box = positions[selectedIndex];
    if (!box) return;
    indicatorX.value = withSpring(box.x, { ...SETTLE });
    indicatorWidth.value = withSpring(box.width, { ...SETTLE });
  }, [indicatorWidth, indicatorX, positions, selectedIndex]);

  const indicatorStyle = useAnimatedStyle(() => ({
    transform: [{ translateX: indicatorX.value }],
    width: indicatorWidth.value,
  }));

  return (
    <View accessibilityRole="tablist" style={styles.segmented}>
      {positions.length > 0 ? <Animated.View pointerEvents="none" style={[styles.segmentIndicator, indicatorStyle]} /> : null}
      {options.map((option, index) => {
        const selected = option.value === value;
        return (
          <PressableScale
            accessibilityRole="tab"
            accessibilityState={{ selected }}
            key={option.value}
            onLayout={(event) => {
              const { x, width } = event.nativeEvent.layout;
              setPositions((current) => {
                const previous = current[index];
                if (previous && previous.x === x && previous.width === width) return current;
                const next = [...current];
                next[index] = { x, width };
                return next;
              });
            }}
            onPress={() => onChange(option.value)}
            style={styles.segment}
          >
            <Text numberOfLines={1} style={selected ? styles.segmentTextActive : styles.segmentText}>{option.label}</Text>
          </PressableScale>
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
  return <View onLayout={onLayout} style={{ width: "100%", maxWidth: 560, alignSelf: "center" }}>
    <Card style={{ gap: spacing.md }}>
      <Text accessibilityRole="header" style={{ color: theme.fg, fontSize: 16, lineHeight: 19, fontWeight: "600" }}>{title}</Text>
      {children}
    </Card>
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
  const confirm = useConfirm();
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
  const confirmReset = async () => {
    const confirmed = await confirm({
      title: SECTION_TITLES.reset,
      message: DISPLAY_COPY.reset,
      confirmLabel: "恢复默认",
      destructive: true,
    });
    if (!confirmed) return;
    resetAppearance();
    setEditMode(dark ? "dark" : "light");
    setDraft(colorDraft({ colorway: DEFAULT_COLORWAY, primary: DEFAULT_PRIMARY, background: null, foreground: null }));
    setColorError("");
  };
  const locateTarget = (event: LayoutChangeEvent) => {
    if (located.current) return;
    located.current = true;
    setScrollY(event.nativeEvent.layout.y);
  };
  const targetLayout = (id: AppearanceSectionId) => section === id ? locateTarget : undefined;
  const muted = { color: theme.muted, fontSize: 14, lineHeight: 21 } as const;
  const sublabel = { color: theme.fg, fontSize: 14, lineHeight: 21, fontWeight: "600" } as const;
  return <Screen title="外观" scroll onBack={onBack} backLabel={backLabel} scrollToY={scrollY}>
    <Text style={muted}>仅此设备 · 外观不会同步到其他设备。</Text>
    {saveError ? <Text accessibilityLiveRegion="polite" accessibilityRole="alert" style={{ color: theme.danger, fontSize: 14, lineHeight: 21 }}>{saveError}</Text> : null}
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
          <Text style={{ color: theme.fg, fontSize: 16, lineHeight: 19, fontWeight: "600" }}>高级设置</Text>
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
  header: { flexDirection: "row", alignItems: "center", gap: spacing.md, minHeight: 56, paddingHorizontal: spacing.lg, paddingVertical: spacing.sm },
  titleBlock: { flex: 1, minWidth: 0, gap: 2 },
  backButton: { minHeight: 44, minWidth: 44, flexDirection: "row", alignItems: "center", gap: 6, justifyContent: "center", paddingHorizontal: 2, flexShrink: 0 },
  backText: { color: theme.accent, fontSize: 14, lineHeight: 21, fontWeight: "600" },
  brand: { width: 28, height: 28, borderRadius: radii.sm, flexShrink: 0 },
  stage: { flex: 1, backgroundColor: theme.bg },
  scroll: { flex: 1, backgroundColor: "transparent" },
  scrollContent: { flexGrow: 1, width: "100%", maxWidth: 1120, alignSelf: "center", padding: spacing.lg, gap: spacing.lg },
  screen: { flex: 1, width: "100%", maxWidth: 1120, alignSelf: "center", padding: spacing.lg, gap: spacing.lg },
  title: { color: theme.fg, fontSize: 22, fontWeight: "600", letterSpacing: -0.22, lineHeight: 26 },
  description: { color: theme.muted, fontSize: 14, lineHeight: 21 },
  card: {
    backgroundColor: theme.panel,
    borderColor: theme.border,
    borderWidth: 1,
    borderRadius: radii.lg,
    elevation: 1,
    gap: spacing.lg,
    padding: spacing.lg,
    shadowOffset: { height: 1, width: 0 },
    shadowOpacity: 0.04,
    shadowRadius: 3,
  },
  field: { gap: spacing.xs },
  fieldAuth: { gap: spacing.sm },
  labelRow: { alignItems: "center", flexDirection: "row", flexWrap: "wrap", gap: spacing.sm, justifyContent: "space-between", minHeight: 20 },
  label: { color: theme.fg, fontSize: 14, lineHeight: 21, fontWeight: "500" },
  labelAuth: { color: theme.fg, fontSize: 14, lineHeight: 21, fontWeight: "500" },
  fieldHint: { color: theme.muted, fontSize: 14, lineHeight: 21 },
  input: {
    backgroundColor: theme.bgSoft,
    borderColor: theme.border,
    borderWidth: 1,
    borderRadius: radii.sm,
    color: theme.fg,
    fontSize: 16,
    lineHeight: 22,
    minHeight: 44,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm,
  },
  inputAuth: {
    backgroundColor: theme.bgSoft,
    borderColor: theme.border,
    borderRadius: radii.sm,
    minHeight: 44,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm,
  },
  inputFocused: { borderColor: theme.ring, borderWidth: 2 },
  inputMultiline: { minHeight: 108, paddingTop: 12, textAlignVertical: "top" },
  passwordToggle: { position: "absolute", right: 0, top: 0, minHeight: 44, minWidth: 48, alignItems: "center", justifyContent: "center" },
  passwordToggleAuth: { top: 0 },
  button: {
    alignItems: "center",
    borderRadius: radii.sm,
    flexDirection: "row",
    gap: spacing.sm,
    justifyContent: "center",
    minHeight: 44,
    paddingHorizontal: spacing.lg,
    paddingVertical: spacing.sm,
  },
  buttonAuth: {
    borderRadius: radii.sm,
    minHeight: 44,
    paddingHorizontal: spacing.lg,
    paddingVertical: spacing.sm,
  },
  primary: { backgroundColor: theme.accent },
  secondary: { backgroundColor: theme.bgDeep },
  outline: { backgroundColor: "transparent", borderColor: theme.border, borderWidth: 1 },
  ghost: { backgroundColor: "transparent" },
  destructive: { backgroundColor: theme.danger },
  dangerOutline: { backgroundColor: "transparent", borderColor: theme.danger, borderWidth: 1 },
  ghostAuth: { borderColor: theme.border, backgroundColor: "transparent" },
  primaryText: { color: theme.onAccent, fontSize: 14, lineHeight: 21, fontWeight: "600", textAlign: "center" },
  outlineText: { color: theme.fg, fontSize: 14, lineHeight: 21, fontWeight: "600", textAlign: "center" },
  destructiveText: { color: theme.bg, fontSize: 14, lineHeight: 21, fontWeight: "600", textAlign: "center" },
  dangerText: { color: theme.danger, fontSize: 14, lineHeight: 21, fontWeight: "600", textAlign: "center" },
  buttonTextAuth: { fontSize: 14, lineHeight: 21, fontWeight: "600" },
  buttonDisabled: { opacity: 0.5 },
  buttonCompact: { paddingHorizontal: 0 },
  buttonTextCompact: { fontSize: 22, lineHeight: 28 },
  muted: { color: theme.muted, fontSize: 14, lineHeight: 21 },
  busy: { flexDirection: "row", gap: 10, alignItems: "center", paddingVertical: spacing.md },
  segmented: {
    flexDirection: "row",
    gap: spacing.xs,
    padding: 4,
    borderWidth: 1,
    borderColor: theme.divider,
    borderRadius: radii.sm,
    backgroundColor: theme.bgDeep,
    position: "relative",
  },
  segmentIndicator: {
    position: "absolute",
    top: 4,
    bottom: 4,
    left: 0,
    borderWidth: 1,
    borderColor: theme.border,
    borderRadius: radii.sm,
    backgroundColor: theme.panel,
  },
  segment: {
    flexGrow: 1,
    flexBasis: 0,
    minWidth: 0,
    minHeight: 44,
    alignItems: "center",
    justifyContent: "center",
    paddingVertical: 10,
    paddingHorizontal: 6,
    borderRadius: radii.sm,
  },
  segmentText: { color: theme.muted, fontSize: 14, lineHeight: 21, fontWeight: "500" },
  segmentTextActive: { color: theme.fg, fontSize: 14, lineHeight: 21, fontWeight: "600" },
}));

const textStylesFor = createStyleCache((theme: Palette) => StyleSheet.create({
  heading: { color: theme.fg, fontSize: 16, lineHeight: 19, fontWeight: "600" },
  body: { color: theme.fg, fontSize: 14, lineHeight: 21 },
  muted: { color: theme.muted, fontSize: 14, lineHeight: 21 },
  error: { color: theme.danger, fontSize: 14, lineHeight: 21 },
  numeric: { fontVariant: ["tabular-nums"] },
}));

export function useTextStyles() {
  const { theme } = useAppearance();
  return textStylesFor(theme);
}

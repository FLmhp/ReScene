import { APPEARANCE_SECTIONS, COLORWAY_OPTIONS, COLORWAY_STORAGE_KEY, DEFAULT_COLORWAY, DENSITY_OPTIONS, DISPLAY_COPY, DISPLAY_STORAGE_KEY, FONT_SIZE_OPTIONS, FONT_SIZE_SCALES, LOG_FONT_OPTIONS, LOG_FONT_SIZE_OPTIONS, MOTION_OPTIONS, PANEL_OPTIONS, THEME_OPTIONS, THEME_STORAGE_KEY, colorDraft, colorwayPrimary, displayLogScale, displayPreferences, modeColorsForDisplay, normalizePrimary, paletteCssVariables, parseColorDraft, resolveDisplayPalette, resolveModePalette, resolvePalette, themePreference, type AppearanceMode, type AppearanceSectionId, type ColorDraft, type DisplayPreferences, type ModeColors, type Palette, type ThemePreference } from "@rescene/design-tokens";
import { Button, Input, Picker, Switch, Text, View } from "@tarojs/components";
import Taro, { useDidHide, useDidShow } from "@tarojs/taro";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type PropsWithChildren } from "react";
import { hasToken, hasVerifiedSession, onSessionChange, verifySession } from "./api";
import { openHome } from "./navigation";
import { StartupSplash, useLaunchStartup } from "./startup";

const ScreenPaletteContext = createContext<Palette>(resolvePalette(DEFAULT_COLORWAY, false));

export function useScreenPalette(): Palette {
  return useContext(ScreenPaletteContext);
}

function systemTheme(): "light" | "dark" | undefined {
  try { return Taro.getAppBaseInfo().theme; }
  catch { return undefined; }
}

type AppearanceState = {
  preference: ThemePreference;
  display: DisplayPreferences;
  dark: boolean;
  setPreference: (value: ThemePreference) => void;
  setDisplay: (value: DisplayPreferences) => void;
  saveError: boolean;
};
const AppearanceContext = createContext<AppearanceState | null>(null);

// Device appearance is cached for the rest of this JS process, but only a
// verified owner may render it. Pages read this snapshot on show instead of
// re-reading storage that may fail between pages.
let activeTheme: ThemePreference | undefined;
let activeDisplay: DisplayPreferences | undefined;
// Keep unsaved changes alive across page-stack transitions when device storage fails.
let unsavedTheme: ThemePreference | undefined;
let unsavedDisplay: DisplayPreferences | undefined;
const ANONYMOUS_DISPLAY = displayPreferences(null);

type Appearance = { preference: ThemePreference; display: DisplayPreferences };

function savedAppearance(): Appearance {
  let preference: ThemePreference;
  if (unsavedTheme) preference = unsavedTheme;
  else if (activeTheme) preference = activeTheme;
  else {
    try { preference = activeTheme = themePreference(Taro.getStorageSync(THEME_STORAGE_KEY)); }
    catch { preference = "system"; }
  }
  let display: DisplayPreferences;
  if (unsavedDisplay) display = unsavedDisplay;
  else if (activeDisplay) display = activeDisplay;
  else {
    try { display = activeDisplay = displayPreferences(Taro.getStorageSync(DISPLAY_STORAGE_KEY), Taro.getStorageSync(COLORWAY_STORAGE_KEY)); }
    catch { display = ANONYMOUS_DISPLAY; }
  }
  return { preference, display };
}

function effectiveAppearance(): Appearance {
  return hasVerifiedSession()
    ? savedAppearance()
    : { preference: "system", display: ANONYMOUS_DISPLAY };
}

// Unsaved appearance belongs to the verified session that produced it. Drop it
// even if no Screen happens to be mounted when that session ends.
onSessionChange(() => {
  if (hasVerifiedSession()) return;
  unsavedTheme = undefined;
  unsavedDisplay = undefined;
});

function applyChrome(isDark: boolean, background: string): void {
  const run = (action: () => Promise<unknown>) => {
    try { void Promise.resolve(action()).catch(() => undefined); } catch { /* Native chrome is unavailable before the page is ready. */ }
  };
  run(() => Taro.setNavigationBarColor({ frontColor: isDark ? "#ffffff" : "#000000", backgroundColor: background }));
  run(() => Taro.setBackgroundColor({ backgroundColor: background, backgroundColorTop: background, backgroundColorBottom: background }));
  run(() => Taro.setBackgroundTextStyle({ textStyle: isDark ? "light" : "dark" }));
}

export function Screen({ children, fill = false, variant, withNav = false }: PropsWithChildren<{ fill?: boolean; variant?: "auth"; withNav?: boolean }>) {
  const [appearance, setAppearance] = useState<Appearance>(effectiveAppearance);
  const [saveError, setSaveError] = useState(() => hasVerifiedSession() && (!!unsavedTheme || !!unsavedDisplay));
  const [system, setSystem] = useState(systemTheme);
  const [viewportWidth, setViewportWidth] = useState(() => {
    try { return Taro.getWindowInfo().windowWidth; } catch { return 0; }
  });
  useEffect(() => {
    if (typeof Taro.onWindowResize !== "function") return;
    // `onWindowResize` reports the new size; `offWindowResize` types the same
    // handler with the generic result, so both shapes must be accepted.
    const update = (event: { errMsg?: string; size?: { windowWidth?: number } }) => {
      const width = event.size?.windowWidth;
      if (typeof width === "number") setViewportWidth(width);
    };
    Taro.onWindowResize(update);
    return () => { try { Taro.offWindowResize(update); } catch { /* The listener is already gone. */ } };
  }, []);
  const { preference, display } = appearance;
  const dark = preference === "dark" || (preference === "system" && system === "dark");
  // Split light/dark selections and per-mode colours resolve once per appearance
  // change; the same resolver feeds the page, native chrome, and log sizing.
  const palette = useMemo(() => resolveDisplayPalette(display, dark), [display, dark]);
  // Re-derive every entry point from the same verified-session snapshot so the
  // initial render, useDidShow, and onThemeChange cannot disagree.
  const syncAppearance = useCallback((systemOverride?: "light" | "dark") => {
    const verified = hasVerifiedSession();
    if (!verified) {
      // Unsaved edits belong to the session that made them and never survive
      // sign-out, expiry, or a failed restore.
      unsavedTheme = undefined;
      unsavedDisplay = undefined;
    }
    const next = verified ? savedAppearance() : { preference: "system" as const, display: ANONYMOUS_DISPLAY };
    setAppearance(next);
    setSaveError(verified && (!!unsavedTheme || !!unsavedDisplay));
    const nextSystem = systemOverride ?? systemTheme();
    setSystem(nextSystem);
    const nextDark = next.preference === "dark" || (next.preference === "system" && nextSystem === "dark");
    applyChrome(nextDark, resolveDisplayPalette(next.display, nextDark).bg);
  }, []);
  const setPreference = (value: ThemePreference) => {
    if (!hasVerifiedSession()) return;
    setAppearance(current => ({ ...current, preference: value }));
    try { Taro.setStorageSync(THEME_STORAGE_KEY, value); activeTheme = value; unsavedTheme = undefined; }
    catch { unsavedTheme = value; }
    setSaveError(!!unsavedTheme || !!unsavedDisplay);
  };
  const setDisplay = (value: DisplayPreferences) => {
    if (!hasVerifiedSession()) return;
    setAppearance(current => ({ ...current, display: value }));
    try { Taro.setStorageSync(DISPLAY_STORAGE_KEY, value); activeDisplay = value; unsavedDisplay = undefined; }
    catch { unsavedDisplay = value; }
    setSaveError(!!unsavedTheme || !!unsavedDisplay);
  };
  useDidShow(() => {
    syncAppearance();
  });
  useEffect(() => {
    applyChrome(dark, palette.bg);
  }, [dark, palette.bg]);
  useEffect(() => onSessionChange(() => syncAppearance()), [syncAppearance]);
  useEffect(() => {
    const change = (event: { theme: "light" | "dark" }) => syncAppearance(event.theme);
    Taro.onThemeChange?.(change);
    return () => Taro.offThemeChange?.(change);
  }, [syncAppearance]);
  const scale = FONT_SIZE_SCALES[display.fontSize];
  const variables = Object.entries(paletteCssVariables(palette)).map(([key, value]) => `${key}:${value}`);
  // rpx keeps growing with the window; above the 750 design width, freeze the
  // size at the value it has on a 750px phone so tablets and desktop windows
  // do not magnify text without bound. Phones keep the exact rpx values.
  const fontUnit = viewportWidth > 750 ? "px" : "rpx";
  for (const base of [22, 24, 26, 28, 30, 32, 34, 36, 40, 44, 48, 56]) variables.push(`--mini-font-${base}:${Math.round(base * scale)}${fontUnit}`);
  // Log text is sized from its own scale, not by multiplying the interface
  // scale again; the 750px freeze applies to both.
  variables.push(`--mini-log-font:${Math.round(26 * displayLogScale(display))}${fontUnit}`);
  const panelChannels = [1, 3, 5].map(index => parseInt(palette.panel.slice(index, index + 2), 16));
  if (panelChannels.every(Number.isFinite)) variables.push(`--chrome-tint:rgba(${panelChannels.join(",")},${display.surface === "solid" ? 1 : 0.94})`);
  const modeColors = modeColorsForDisplay(display, dark);
  return <View className={`screen${fill ? " screen-fill" : ""}${withNav ? " screen-with-nav" : ""}${variant ? ` screen-${variant}` : ""} theme-${dark ? "dark" : "light"} palette-${modeColors.colorway} surface-${display.surface} density-${display.density} motion-${display.motion} log-font-${display.logFont} log-size-${display.logFontSize}`} style={variables.join(";")}>
    <ScreenPaletteContext.Provider value={palette}>
      <AppearanceContext.Provider value={{ preference, display, dark, setPreference, setDisplay, saveError }}>{children}</AppearanceContext.Provider>
    </ScreenPaletteContext.Provider>
  </View>;
}

const ADVANCED_APPEARANCE_SECTIONS: readonly AppearanceSectionId[] = ["logs", "motion", "reset"];

function appearanceLabel(id: AppearanceSectionId): string {
  return APPEARANCE_SECTIONS.find(section => section.id === id)?.label ?? id;
}

function modeColorsWith(
  current: Record<AppearanceMode, ModeColors | null>,
  mode: AppearanceMode,
  slot: ModeColors | null,
): Record<AppearanceMode, ModeColors | null> {
  return mode === "light" ? { ...current, light: slot } : { ...current, dark: slot };
}

function AppearancePicker({ label, value, options, onChange }: {
  label: string;
  value: string;
  options: readonly { value: string; label: string }[];
  onChange: (value: string) => void;
}) {
  const index = Math.max(0, options.findIndex(item => item.value === value));
  return <View className="appearance-field">
    <Text className="label">{label}</Text>
    <Picker mode="selector" range={options.map(item => item.label)} value={index} onChange={event => {
      const option = options[Number(event.detail.value)];
      if (option) onChange(option.value);
    }}>
      <View className="appearance-picker" aria-label={`${label}：${options[index]?.label ?? ""}`}>{options[index]?.label ?? ""} ▾</View>
    </Picker>
  </View>;
}

function ModePreview({ palette }: { palette: Palette }) {
  return <View className="appearance-mode-preview" style={`background:${palette.bg}`}>
    <View className="appearance-mode-panel" style={`background:${palette.panel};border-color:${palette.borderSoft}`} />
    <View className="appearance-mode-accent" style={`background:${palette.accent}`} />
  </View>;
}

export function AppearancePage({ target }: { target?: AppearanceSectionId } = {}) {
  // Only the protected settings route renders this, inside a workspace Screen.
  return <AppearanceForm target={target} />;
}

function AppearanceForm({ target }: { target?: AppearanceSectionId }) {
  const appearance = useContext(AppearanceContext);
  if (!appearance) throw new Error("AppearanceForm requires Screen");
  const { preference, display, dark, setPreference, setDisplay, saveError } = appearance;
  const palette = useScreenPalette();
  // Use the Screen's resolved mode so enabling split editing defaults to what
  // the user actually sees, including a system change received while mounted.
  const currentMode: AppearanceMode = dark ? "dark" : "light";
  const [editor, setEditor] = useState<AppearanceMode>(currentMode);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const activeEditor = display.splitColors ? editor : null;
  const inherited: ModeColors = { colorway: display.colorway, primary: display.primary, background: null, foreground: null };
  const selection = activeEditor ? display.modeColors[activeEditor] ?? inherited : inherited;
  const selectionKey = `${activeEditor ?? "unified"}|${selection.colorway}|${selection.primary}|${selection.background ?? ""}|${selection.foreground ?? ""}`;
  const [draft, setDraft] = useState<ColorDraft>(() => colorDraft(selection));
  const [draftError, setDraftError] = useState("");
  const selectionKeyRef = useRef(selectionKey);
  useEffect(() => {
    if (selectionKeyRef.current === selectionKey) return;
    selectionKeyRef.current = selectionKey;
    setDraft(colorDraft(selection));
    setDraftError("");
  }, [selectionKey]); // The key changes only when the committed selection changes.

  const parsed = parseColorDraft(draft, selection, activeEditor);
  const previewDisplay = "error" in parsed
    ? display
    : activeEditor
      ? { ...display, splitColors: true, modeColors: modeColorsWith(display.modeColors, activeEditor, parsed.colors) }
      : { ...display, colorway: parsed.colors.colorway, primary: parsed.colors.primary };
  const previewLight = resolveDisplayPalette(previewDisplay, false);
  const previewDark = resolveDisplayPalette(previewDisplay, true);
  const draftSwatch = normalizePrimary(draft.primary) ?? colorwayPrimary(selection.colorway, selection.primary);
  const committedDraft = colorDraft(selection);
  const draftDirty = draft.primary !== committedDraft.primary
    || draft.background !== committedDraft.background
    || draft.foreground !== committedDraft.foreground;

  const editDraft = (key: keyof ColorDraft, value: string) => {
    setDraft(current => ({ ...current, [key]: value }));
    setDraftError("");
  };
  // Committed actions replace the draft even when the normalized values match
  // the current selection, where a selection-key change alone would not fire.
  const resetDraft = (next: ModeColors) => {
    setDraft(colorDraft(next));
    setDraftError("");
  };
  const chooseColorway = (value: (typeof COLORWAY_OPTIONS)[number]["value"]) => {
    if (activeEditor) {
      const next = { ...selection, colorway: value };
      // A slot may carry an explicit background or text colour, so the new
      // preset is only committed when that mode still passes contrast.
      if (!resolveModePalette(next, activeEditor === "dark")) { setDraftError(DISPLAY_COPY.lowContrast); return; }
      resetDraft(next);
      setDisplay({ ...display, modeColors: modeColorsWith(display.modeColors, activeEditor, next) });
      return;
    }
    resetDraft({ ...inherited, colorway: value });
    setDisplay({ ...display, colorway: value });
  };
  const applyColors = () => {
    if ("error" in parsed) { setDraftError(parsed.error); return; }
    resetDraft(parsed.colors);
    if (activeEditor) {
      setDisplay({ ...display, modeColors: modeColorsWith(display.modeColors, activeEditor, parsed.colors) });
      return;
    }
    // Unified mode only edits the shared preset and primary; saved per-mode
    // overrides stay untouched so re-enabling split colours restores them.
    setDisplay({ ...display, colorway: parsed.colors.colorway, primary: parsed.colors.primary });
  };
  const resetAppearance = async () => {
    let confirmed = false;
    try { confirmed = (await Taro.showModal({ title: "恢复默认外观", content: DISPLAY_COPY.reset, confirmText: "恢复", cancelText: "取消" })).confirm; }
    catch { return; }
    if (!confirmed) return;
    const defaults = displayPreferences(null);
    setPreference("system");
    setDisplay(defaults);
    resetDraft({ colorway: defaults.colorway, primary: defaults.primary, background: null, foreground: null });
    setAdvancedOpen(false);
  };

  const openedTarget = useRef<AppearanceSectionId | null>(null);
  const scrolledTarget = useRef<AppearanceSectionId | null>(null);
  useEffect(() => {
    if (!target || !ADVANCED_APPEARANCE_SECTIONS.includes(target) || openedTarget.current === target) return;
    openedTarget.current = target;
    setAdvancedOpen(true);
  }, [target]);
  useEffect(() => {
    if (!target || (ADVANCED_APPEARANCE_SECTIONS.includes(target) && !advancedOpen)) return;
    if (scrolledTarget.current === target) return;
    scrolledTarget.current = target;
    Taro.nextTick(() => {
      void Taro.pageScrollTo({ selector: `#appearance-${target}`, offsetTop: -12, duration: 0 }).catch(() => undefined);
    });
  }, [target, advancedOpen]);

  return <View className="appearance-page">
    <View id="appearance-mode" className="appearance-section">
      <Text className="label">{appearanceLabel("mode")}</Text>
      <View className="appearance-mode-options" role="radiogroup" aria-label="外观模式">
        {THEME_OPTIONS.map(option => {
          const selected = preference === option.value;
          const sample = option.value === "light" ? previewLight : option.value === "dark" ? previewDark : null;
          return <View key={option.value} className={`appearance-mode-option${selected ? " active" : ""}`} role="radio" hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} aria-checked={selected} aria-label={`外观模式：${option.label}`} onClick={() => setPreference(option.value)}>
            <View className="appearance-mode-swatch">
              {sample ? <ModePreview palette={sample} /> : <>
                <ModePreview palette={previewLight} />
                <ModePreview palette={previewDark} />
              </>}
            </View>
            <Text>{option.label}</Text>
          </View>;
        })}
      </View>
    </View>

    <View id="appearance-colors" className="appearance-section">
      <Text className="label">{appearanceLabel("colors")}</Text>
      <View className="appearance-row">
        <Text className="muted">{DISPLAY_COPY.split}</Text>
        <Switch checked={display.splitColors} color={palette.accent} onChange={event => {
          if (event.detail.value) setEditor(currentMode);
          setDisplay({ ...display, splitColors: event.detail.value });
        }} />
      </View>
      {display.splitColors ? <View className="segmented appearance-target" role="radiogroup" aria-label="编辑浅色或深色" style={`--index:${activeEditor === "dark" ? 1 : 0};--tab-count:2`}>
        <View className="segmented-indicator" aria-hidden />
        {(["light", "dark"] as const).map(mode => <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} key={mode} className={`button tab${activeEditor === mode ? " active" : ""}`} aria-pressed={activeEditor === mode} onClick={() => setEditor(mode)}>{mode === "light" ? "浅色" : "深色"}</Button>)}
      </View> : null}
      <Text className="muted">{activeEditor ? "仅编辑当前模式的配色；切换目标不会改变整端主题。" : "统一配色同时用于浅色和深色。"}</Text>
      <View className="colorway-grid" role="radiogroup" aria-label="配色预设">
        {COLORWAY_OPTIONS.map(option => {
          const selected = option.value === selection.colorway;
          return <View key={option.value} className={`colorway-option${selected ? " active" : ""}`} role="radio" hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} aria-checked={selected}
            aria-label={`配色：${option.label}`} onClick={() => chooseColorway(option.value)}>
            <View className="colorway-chip" style={`background:${colorwayPrimary(option.value, normalizePrimary(draft.primary) ?? selection.primary)}`} />
            <Text>{option.label}</Text>
          </View>;
        })}
      </View>
      <Text className="label">主色</Text>
      <View className="appearance-primary">
        <View className="appearance-swatch" style={`background:${draftSwatch}`} />
        <Input className="input" value={draft.primary} maxlength={7} placeholder="#28536B" aria-label="主色调 HEX"
          onInput={event => editDraft("primary", event.detail.value)} />
      </View>
      {activeEditor ? <>
        <Text className="label">背景色</Text>
        <Input className="input" value={draft.background} maxlength={7} placeholder="留空跟随预设" aria-label="背景色 HEX"
          onInput={event => editDraft("background", event.detail.value)} />
        <Text className="label">文字色</Text>
        <Input className="input" value={draft.foreground} maxlength={7} placeholder="留空跟随预设" aria-label="文字色 HEX"
          onInput={event => editDraft("foreground", event.detail.value)} />
      </> : null}
      <Text className="muted">主色、背景和文字色一次提交；主色留空使用默认主色，背景或文字留空表示跟随预设。</Text>
      {draftError ? <Text className="error">{draftError}</Text> : null}
      <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button" onClick={applyColors}>{DISPLAY_COPY.apply}</Button>
      {draftDirty ? <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact" onClick={() => { setDraft(committedDraft); setDraftError(""); }}>取消修改</Button> : null}
      {activeEditor && display.modeColors[activeEditor]
        ? <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost compact" onClick={() => {
          if (!activeEditor) return;
          setDisplay({ ...display, modeColors: modeColorsWith(display.modeColors, activeEditor, null) });
          resetDraft(inherited);
        }}>{DISPLAY_COPY.inherit}</Button>
        : null}
      <View className="appearance-preview-grid" aria-label="配色预览">
        {([{ label: "浅色", sample: previewLight }, { label: "深色", sample: previewDark }] as const).map(({ label, sample }) => <View key={label} className="appearance-preview-card" style={`background:${sample.bg};border-color:${sample.border}`}>
          <View className="appearance-preview-head">
            <Text style={`color:${sample.fg}`}>{label}预览</Text>
            <View className="appearance-preview-dot" style={`background:${sample.accent}`} />
          </View>
          <Text style={`color:${sample.muted}`}>次级文字</Text>
          <View className="appearance-preview-token">
            <Text style={`color:${sample.muted}`}>主操作</Text>
            <View className="appearance-preview-token-chip" style={`background:${sample.accent}`} />
          </View>
        </View>)}
      </View>
    </View>

    <View id="appearance-layout" className="appearance-section">
      <Text className="label">{appearanceLabel("layout")}</Text>
      <AppearancePicker label="界面字号" value={display.fontSize} options={FONT_SIZE_OPTIONS}
        onChange={value => setDisplay({ ...display, fontSize: value as DisplayPreferences["fontSize"] })} />
      <AppearancePicker label="布局密度" value={display.density} options={DENSITY_OPTIONS}
        onChange={value => setDisplay({ ...display, density: value as DisplayPreferences["density"] })} />
      <AppearancePicker label="面板效果" value={display.surface} options={PANEL_OPTIONS}
        onChange={value => setDisplay({ ...display, surface: value as DisplayPreferences["surface"] })} />
    </View>

    <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" onClick={() => setAdvancedOpen(open => !open)}>{advancedOpen ? "收起高级设置" : "高级设置：运行日志、动效与重置"}</Button>
    {advancedOpen ? <View className="appearance-advanced">
      <View id="appearance-logs" className="appearance-section">
        <Text className="label">{appearanceLabel("logs")}</Text>
        <AppearancePicker label="日志字号" value={display.logFontSize} options={LOG_FONT_SIZE_OPTIONS}
          onChange={value => setDisplay({ ...display, logFontSize: value as DisplayPreferences["logFontSize"] })} />
        <AppearancePicker label="日志字体" value={display.logFont} options={LOG_FONT_OPTIONS}
          onChange={value => setDisplay({ ...display, logFont: value as DisplayPreferences["logFont"] })} />
      </View>
      <View id="appearance-motion" className="appearance-section">
        <Text className="label">{appearanceLabel("motion")}</Text>
        <AppearancePicker label="动效" value={display.motion} options={MOTION_OPTIONS}
          onChange={value => setDisplay({ ...display, motion: value as DisplayPreferences["motion"] })} />
        <Text className="muted">系统开启减少动态效果时始终优先；微信端仅在系统允许动态效果时播放短淡入，否则静态显示。</Text>
      </View>
      <View id="appearance-reset" className="appearance-section">
        <Text className="label">{appearanceLabel("reset")}</Text>
        <Text className="muted">{DISPLAY_COPY.reset}</Text>
        <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" onClick={() => void resetAppearance()}>{appearanceLabel("reset")}</Button>
      </View>
    </View> : null}

    {saveError && <View className="error" role="status"><Text>未能保存到此设备</Text></View>}
  </View>;
}

export function WorkspaceEntry({ children, hasTarget = true }: PropsWithChildren<{ hasTarget?: boolean }>) {
  const [allowed, setAllowed] = useState(() => hasTarget && hasVerifiedSession());
  const [checking, setChecking] = useState(() => hasTarget && !hasVerifiedSession() && hasToken());
  const startup = useLaunchStartup(checking);
  const [error, setError] = useState("");
  const pending = useRef(false);
  const shown = useRef(true);
  const goHome = () => { void openHome().catch(() => undefined); };
  const verify = useCallback(async () => {
    if (pending.current) return;
    if (!hasTarget) { goHome(); return; }
    if (hasVerifiedSession()) {
      setAllowed(true);
      setChecking(false);
      setError("");
      return;
    }
    if (!hasToken()) {
      setAllowed(false);
      setChecking(false);
      goHome();
      return;
    }
    if (!shown.current) return;
    pending.current = true;
    setChecking(true);
    setError("");
    try {
      const user = await verifySession();
      if (!shown.current) return;
      if (user && hasVerifiedSession()) {
        setAllowed(true);
        setError("");
        return;
      }
      setAllowed(false);
      if (!hasToken()) goHome();
      else setError("登录状态已变化，请重试。");
    } catch {
      if (!shown.current) return;
      setAllowed(false);
      // A failed network check keeps the stored credential and this page so the
      // user can retry instead of being sent home as if signed out.
      setError("无法验证登录状态，请检查网络后重试。");
    } finally {
      pending.current = false;
      if (shown.current) setChecking(false);
    }
  }, [hasTarget]);
  useDidShow(() => { shown.current = true; void verify(); });
  useDidHide(() => { shown.current = false; });
  useEffect(() => () => { shown.current = false; }, []);
  useEffect(() => onSessionChange(() => {
    if (!hasVerifiedSession()) {
      setAllowed(false);
      setChecking(false);
    }
  }), []);
  if (allowed && hasTarget) return children;
  if (startup) return <Screen><StartupSplash onBack={goHome} /></Screen>;
  return (
    <Screen>
      <Text className="title">{checking ? "正在恢复登录…" : error ? "无法确认登录状态" : "请先登录"}</Text>
      {!checking && error ? <Text className="error">{error}</Text> : null}
      {!checking && error && hasToken() ? <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button" onClick={() => void verify()}>重试</Button> : null}
      <Button hoverClass="button-hover" hoverStartTime={0} hoverStayTime={100} className="button ghost" onClick={goHome}>返回首页</Button>
    </Screen>
  );
}

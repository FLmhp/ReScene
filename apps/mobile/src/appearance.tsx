import {
  COLORWAY_STORAGE_KEY, DEFAULT_COLORWAY, DISPLAY_STORAGE_KEY, FONT_SIZE_SCALES, THEME_STORAGE_KEY,
  displayPreferences, displayLogScale, lightColors, resolveDisplayPalette, themePreference,
  type Colorway, type DisplayPreferences, type Palette, type ThemePreference,
} from "@rescene/design-tokens";
import * as FileSystem from "expo-file-system/legacy";
import { createContext, useContext, useEffect, useMemo, useRef, useState, type PropsWithChildren } from "react";
import { AccessibilityInfo, useColorScheme } from "react-native";

const preferenceFile = `${FileSystem.documentDirectory}${THEME_STORAGE_KEY}.json`;
const colorwayFile = `${FileSystem.documentDirectory}${COLORWAY_STORAGE_KEY}.json`;
const displayFile = `${FileSystem.documentDirectory}${DISPLAY_STORAGE_KEY}.json`;
const defaults = displayPreferences(null);
type Appearance = {
  theme: Palette; dark: boolean; preference: ThemePreference; colorway: Colorway;
  display: DisplayPreferences; scale: number; saveError: string;
  density: DisplayPreferences["density"]; logScale: number; logFont: DisplayPreferences["logFont"];
  reduceMotion: boolean;
  setPreference: (value: ThemePreference) => void;
  setColorway: (value: Colorway) => void;
  setDisplay: (value: Partial<DisplayPreferences>) => void;
  resetAppearance: () => void;
};
const AppearanceContext = createContext<Appearance>({
  theme: lightColors, dark: false, preference: "system", colorway: DEFAULT_COLORWAY, display: defaults, scale: 1, saveError: "",
  density: "comfortable", logScale: 1, logFont: "monospace", reduceMotion: true,
  setPreference: () => undefined, setColorway: () => undefined, setDisplay: () => undefined, resetAppearance: () => undefined,
});

export function AppearanceProvider({ children, active }: PropsWithChildren<{ active: boolean }>) {
  const system = useColorScheme();
  // Unknown system state stays reduced until the platform answers; a change event always wins
  // over the initial query so a stale async answer cannot undo it.
  const [systemReduceMotion, setSystemReduceMotion] = useState(true);
  const reduceMotionChanged = useRef(false);
  useEffect(() => {
    let mounted = true;
    const subscription = AccessibilityInfo.addEventListener("reduceMotionChanged", (enabled) => {
      reduceMotionChanged.current = true;
      if (mounted) setSystemReduceMotion(enabled);
    });
    void AccessibilityInfo.isReduceMotionEnabled()
      .then((enabled) => { if (mounted && !reduceMotionChanged.current) setSystemReduceMotion(enabled); })
      .catch(() => undefined);
    return () => {
      mounted = false;
      subscription.remove();
    };
  }, []);
  const [preference, updatePreference] = useState<ThemePreference>("system");
  const [display, updateDisplay] = useState<DisplayPreferences>(defaults);
  const [saveError, setSaveError] = useState("");
  const currentDisplay = useRef(display);
  const changed = useRef({ theme: false, display: new Set<keyof DisplayPreferences>() });
  const pendingWrite = useRef<Promise<void>>(Promise.resolve());
  const failedFiles = useRef(new Set<string>());
  const ready = useRef<{ promise: Promise<void>; resolve: () => void } | null>(null);
  if (!ready.current) {
    let resolve!: () => void;
    const promise = new Promise<void>((done) => { resolve = done; });
    ready.current = { promise, resolve };
  }
  useEffect(() => {
    let mounted = true;
    const read = (file: string) => FileSystem.readAsStringAsync(file).catch(() => null);
    void Promise.all([read(preferenceFile), read(colorwayFile), read(displayFile)]).then(([storedTheme, legacy, storedDisplay]) => {
      if (mounted) {
        if (!changed.current.theme && storedTheme !== null) {
          let stored: unknown = storedTheme;
          try { stored = JSON.parse(storedTheme); } catch { /* keep the raw value */ }
          updatePreference(themePreference(stored));
        }
        let legacyValue: unknown;
        try { legacyValue = legacy === null ? undefined : JSON.parse(legacy); } catch { legacyValue = legacy ?? undefined; }
        const loaded = displayPreferences(storedDisplay, legacyValue);
        for (const key of changed.current.display) Object.assign(loaded, { [key]: currentDisplay.current[key] });
        currentDisplay.current = loaded;
        updateDisplay(loaded);
      }
      ready.current?.resolve();
    });
    return () => { mounted = false; };
  }, []);
  const store = (file: string, value: () => unknown) => {
    pendingWrite.current = pendingWrite.current.then(async () => {
      await ready.current!.promise;
      try {
        await FileSystem.writeAsStringAsync(file, JSON.stringify(value()));
        failedFiles.current.delete(file);
      } catch {
        failedFiles.current.add(file);
      }
      setSaveError(failedFiles.current.size ? "未能保存到此设备" : "");
    });
  };
  const setPreference = (value: ThemePreference) => {
    changed.current.theme = true;
    updatePreference(value);
    store(preferenceFile, () => value);
  };
  const setDisplay = (value: Partial<DisplayPreferences>) => {
    for (const key of Object.keys(value) as (keyof DisplayPreferences)[]) changed.current.display.add(key);
    currentDisplay.current = { ...currentDisplay.current, ...value };
    updateDisplay(currentDisplay.current);
    store(displayFile, () => currentDisplay.current);
  };
  const setColorway = (value: Colorway) => setDisplay({ colorway: value });
  const resetAppearance = () => { setPreference("system"); setDisplay(defaults); };
  // Only an established session may show this device's saved appearance. Anonymous, restoring,
  // expired and unverified-offline states stay on system + DEFAULT_COLORWAY without rewriting it.
  const effectivePreference = active ? preference : "system";
  const effectiveDisplay = active ? display : defaults;
  const dark = effectivePreference === "dark" || (effectivePreference === "system" && system === "dark");
  const theme = useMemo(
    () => resolveDisplayPalette(effectiveDisplay, dark),
    [dark, effectiveDisplay],
  );
  return <AppearanceContext.Provider value={{
    theme, dark, preference: effectivePreference, colorway: effectiveDisplay.colorway, display: effectiveDisplay,
    scale: FONT_SIZE_SCALES[effectiveDisplay.fontSize], saveError: active ? saveError : "",
    density: effectiveDisplay.density,
    logScale: displayLogScale(effectiveDisplay),
    logFont: effectiveDisplay.logFont,
    reduceMotion: effectiveDisplay.motion === "reduce" || systemReduceMotion,
    setPreference, setColorway, setDisplay, resetAppearance,
  }}>{children}</AppearanceContext.Provider>;
}

export const useAppearance = () => useContext(AppearanceContext);

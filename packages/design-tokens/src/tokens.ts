/**
 * Shared design variables for Web, Desktop, Mobile, and the Mini Program.
 *
 * Keep these literals in sync with web.css and apps/miniapp/src/app.css.
 */

export const darkColors = {
  bg: "#0B1120",
  bgDeep: "#060A13",
  bgSoft: "#111827",
  panel: "#111827",
  panelAlt: "#0F172A",
  surface: "rgba(255,255,255,0.04)",
  surfaceStrong: "rgba(255,255,255,0.08)",
  border: "#334155",
  borderSoft: "#1E293B",
  divider: "#1E293B",
  fg: "#F1F5F9",
  muted: "#94A3B8",
  accent: "#6EE7B7",
  accentStrong: "#A7F3D0",
  accentAlt: "#5EEAD4",
  onAccent: "#06281F",
  danger: "#FCA5A5",
  success: "#6EE7B7",
  warning: "#FCD34D",
  overlay: "rgba(0,0,0,0.72)",
  canvas: "#070A0F",
  ring: "#93B4FF",
} as const;

export type Palette = { [Key in keyof typeof darkColors]: string };

export const lightColors: Palette = {
  bg: "#F8FAFC", bgDeep: "#F1F5F9", bgSoft: "#FFFFFF",
  panel: "#FFFFFF", panelAlt: "#F8FAFC", surface: "#FFFFFF",
  surfaceStrong: "#EFF6FF", border: "#CBD5E1", borderSoft: "#E2E8F0",
  divider: "#E2E8F0", fg: "#0F172A", muted: "#475569",
  accent: "#047857", accentStrong: "#065F46", accentAlt: "#0F766E",
  onAccent: "#FFFFFF", danger: "#B91C1C", success: "#047857", warning: "#B45309",
  overlay: "rgba(15,23,42,0.56)", canvas: "#070A0F", ring: "#2563EB",
};

const ultramarine = {
  light: {
    ...lightColors,
    accent: "#1D4ED8", accentStrong: "#1E40AF", accentAlt: "#2563EB", onAccent: "#FFFFFF", ring: "#2563EB",
  },
  dark: {
    ...darkColors,
    accent: "#93B4FF", accentStrong: "#B4C6FF", accentAlt: "#7DD3FC", onAccent: "#0B1120", ring: "#93B4FF",
  },
} satisfies Record<"light" | "dark", Palette>;

const ink = {
  light: {
    ...lightColors,
    accent: "#3B4657", accentStrong: "#2B3442", accentAlt: "#4C5C73", onAccent: "#FFFFFF",
  },
  dark: {
    ...darkColors,
    accent: "#CFD6E3", accentStrong: "#E0E5ED", accentAlt: "#BFCDE6", onAccent: "#202631",
  },
} satisfies Record<"light" | "dark", Palette>;

/** shadcn zinc: neutral greys with a near-black primary; the default for every unsaved device. */
const zinc = {
  light: {
    ...lightColors,
    bg: "#FFFFFF", bgDeep: "#F4F4F5", bgSoft: "#FFFFFF", panel: "#FFFFFF", panelAlt: "#FAFAFA",
    surface: "#FFFFFF", surfaceStrong: "#F4F4F5", border: "#E4E4E7", borderSoft: "#F4F4F5", divider: "#E4E4E7",
    fg: "#09090B", muted: "#52525B", accent: "#18181B", accentStrong: "#09090B", accentAlt: "#3F3F46",
    onAccent: "#FAFAFA", danger: "#B91C1C", success: "#15803D", warning: "#B45309",
    overlay: "rgba(9,9,11,0.56)", ring: "#52525B",
  },
  dark: {
    ...darkColors,
    bg: "#09090B", bgDeep: "#131316", bgSoft: "#18181B", panel: "#111113", panelAlt: "#18181B",
    surface: "rgba(255,255,255,0.04)", surfaceStrong: "rgba(255,255,255,0.08)", border: "#3F3F46",
    borderSoft: "#27272A", divider: "#27272A", fg: "#FAFAFA", muted: "#A1A1AA", accent: "#FAFAFA",
    accentStrong: "#FFFFFF", accentAlt: "#D4D4D8", onAccent: "#18181B", danger: "#FCA5A5",
    success: "#86EFAC", warning: "#FCD34D", ring: "#A1A1AA",
  },
} satisfies Record<"light" | "dark", Palette>;

/** Classical colourways are named with four-character phrases, colour word first. */
export const COLORWAY_OPTIONS = [
  { value: "zinc", label: "素白玄墨" },
  { value: "jade", label: "青瓷素影" },
  { value: "ultramarine", label: "群青远山" },
  { value: "ink", label: "墨染松烟" },
  { value: "rouge", label: "胭脂海棠" },
  { value: "cinnabar", label: "朱砂落印" },
  { value: "ochre", label: "赭石秋峦" },
  { value: "indigo", label: "靛青夜泊" },
  { value: "custom", label: "自定主色" },
] as const;
export type Colorway = (typeof COLORWAY_OPTIONS)[number]["value"];
/** A device with no stored preference starts on the system theme and 素白玄墨. */
export const DEFAULT_COLORWAY: Colorway = "zinc";
export const COLORWAY_STORAGE_KEY = "rescene-colorway";

const palettes = { zinc, jade: { light: lightColors, dark: darkColors }, ultramarine, ink };
const primaryColors = { rouge: "#9E3150", cinnabar: "#B3483D", ochre: "#915A35", indigo: "#28536B" } as const;

/** Hue samples shown by the rounded preview squares; independent of the active theme. */
const PALETTE_PRIMARIES: Record<Exclude<Colorway, "custom">, string> = {
  zinc: zinc.light.accent,
  jade: lightColors.accent,
  ultramarine: ultramarine.light.accent,
  ink: ink.light.accent,
  ...primaryColors,
};

export function colorwayPrimary(colorway: Colorway, customPrimary?: string): string {
  return colorway === "custom" ? normalizePrimary(customPrimary) ?? DEFAULT_PRIMARY : PALETTE_PRIMARIES[colorway];
}
export const DEFAULT_PRIMARY = "#1D4ED8";
export const DISPLAY_STORAGE_KEY = "rescene-display";
export const FONT_SIZE_SCALES = { standard: 1, large: 1.15, "extra-large": 1.3 } as const;
export type FontSizeScale = keyof typeof FONT_SIZE_SCALES;
export type AppearanceMode = "light" | "dark";
export type ModeColors = {
  colorway: Colorway;
  primary: string;
  background: string | null;
  foreground: string | null;
};
export type DisplayPreferences = {
  colorway: Colorway;
  primary: string;
  fontSize: FontSizeScale;
  surface: "auto" | "solid";
  splitColors: boolean;
  modeColors: Record<AppearanceMode, ModeColors | null>;
  density: "comfortable" | "compact";
  motion: "system" | "reduce";
  logFontSize: "interface" | FontSizeScale;
  logFont: "monospace" | "interface";
};

export function normalizePrimary(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const match = /^#?([0-9a-fA-F]{6})$/.exec(value.trim());
  return match ? `#${match[1].toUpperCase()}` : null;
}

export function colorwayPreference(value: unknown): Colorway {
  return COLORWAY_OPTIONS.some(option => option.value === value) ? value as Colorway : DEFAULT_COLORWAY;
}

function isColorway(value: unknown): value is Colorway {
  return COLORWAY_OPTIONS.some(option => option.value === value);
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function storedModeColors(value: unknown, dark: boolean): ModeColors | null {
  const data = record(value);
  if (!isColorway(data.colorway)) return null;
  const selection = {
    colorway: data.colorway,
    primary: normalizePrimary(data.primary) ?? DEFAULT_PRIMARY,
    background: normalizePrimary(data.background),
    foreground: normalizePrimary(data.foreground),
  };
  return resolveModePalette(selection, dark) ? selection : { ...selection, background: null, foreground: null };
}

export function displayPreferences(value: unknown, legacyColorway?: unknown): DisplayPreferences {
  if (typeof value === "string") {
    try { value = JSON.parse(value); } catch { /* A legacy preset may be unquoted. */ }
  }
  const data = record(value);
  const modes = record(data.modeColors);
  return {
    colorway: isColorway(data.colorway) ? data.colorway : isColorway(value) ? value : colorwayPreference(legacyColorway),
    primary: normalizePrimary(data.primary) ?? DEFAULT_PRIMARY,
    fontSize: data.fontSize === "large" || data.fontSize === "extra-large" ? data.fontSize : "standard",
    surface: data.surface === "solid" ? "solid" : "auto",
    splitColors: data.splitColors === true,
    modeColors: { light: storedModeColors(modes.light, false), dark: storedModeColors(modes.dark, true) },
    density: data.density === "compact" ? "compact" : "comfortable",
    motion: data.motion === "reduce" ? "reduce" : "system",
    logFontSize: data.logFontSize === "standard" || data.logFontSize === "large" || data.logFontSize === "extra-large"
      ? data.logFontSize : "interface",
    logFont: data.logFont === "interface" ? "interface" : "monospace",
  };
}

type RGB = [number, number, number];
const rgb = (hex: string): RGB => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16)) as RGB;
const hex = (channels: RGB): string => `#${channels.map(c => c.toString(16).padStart(2, "0")).join("").toUpperCase()}`;
const mix = (from: RGB, to: RGB, amount: number): RGB => from.map((c, i) => Math.round(c * (1 - amount) + to[i] * amount)) as RGB;
const WHITE: RGB = [255, 255, 255];
const BLACK: RGB = [0, 0, 0];
function luminance(color: RGB): number {
  const linear = color.map(channel => {
    const value = channel / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  });
  return linear[0] * 0.2126 + linear[1] * 0.7152 + linear[2] * 0.0722;
}
function contrast(a: RGB, b: RGB): number {
  const x = luminance(a), y = luminance(b);
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}
function legible(base: RGB, direction: RGB, backgrounds: RGB[], minimum = 4.5): RGB {
  for (let step = 0; step <= 100; step++) {
    const candidate = mix(base, direction, step / 100);
    if (backgrounds.every(background => contrast(candidate, background) >= minimum)) return candidate;
  }
  return direction;
}

export function deriveMonochromePalette(primary: string, dark: boolean): Palette {
  const source = rgb(normalizePrimary(primary) ?? DEFAULT_PRIMARY);
  const w = (p: number) => mix(WHITE, source, p / 100);
  const b = (p: number) => mix(BLACK, source, p / 100);
  const bg = dark ? b(13) : w(4);
  let bgDeep = dark ? b(7) : w(15);
  let bgSoft = dark ? b(28) : w(2);
  if (Math.max(...bgSoft.map((channel, i) => Math.abs(channel - bgDeep[i]))) < 8) {
    if (dark) bgSoft = mix(bgSoft, WHITE, 0.08);
    else bgDeep = mix(bgDeep, BLACK, 0.08);
  }
  const panel = dark ? b(18) : w(1);
  const panelAlt = dark ? b(13) : w(5);
  const surface = dark ? b(17) : w(3);
  const surfaceStrong = dark ? b(25) : w(14);
  const backgrounds = [bg, bgDeep, bgSoft, panel, panelAlt, surface, surfaceStrong];
  const direction = dark ? WHITE : BLACK;
  const text = (base: RGB) => hex(legible(base, direction, backgrounds));
  const onAccent = dark ? BLACK : WHITE;
  const accent = (base: RGB) => hex(legible(base, direction, [...backgrounds, onAccent]));
  return {
    ...(dark ? darkColors : lightColors),
    bg: hex(bg), bgDeep: hex(bgDeep), bgSoft: hex(bgSoft), panel: hex(panel),
    panelAlt: hex(panelAlt), surface: hex(surface), surfaceStrong: hex(surfaceStrong),
    border: hex(dark ? b(62) : b(45)), borderSoft: hex(dark ? b(38) : w(23)),
    divider: hex(dark ? b(25) : w(11)), fg: text(dark ? w(8) : b(20)),
    muted: text(dark ? w(26) : b(34)), accent: accent(dark ? w(28) : b(52)),
    accentStrong: accent(dark ? w(20) : b(42)), accentAlt: accent(dark ? w(24) : b(46)),
    onAccent: hex(onAccent),
  };
}

export function resolvePalette(colorway: Colorway, dark: boolean, customPrimary?: string): Palette {
  if (colorway === "zinc" || colorway === "jade" || colorway === "ultramarine" || colorway === "ink") {
    return palettes[colorway][dark ? "dark" : "light"];
  }
  return deriveMonochromePalette(colorway === "custom" ? customPrimary ?? DEFAULT_PRIMARY : primaryColors[colorway], dark);
}

export function modeColorsForDisplay(display: DisplayPreferences, dark: boolean): ModeColors {
  const slot = display.splitColors ? display.modeColors[dark ? "dark" : "light"] : null;
  return slot ?? { colorway: display.colorway, primary: display.primary, background: null, foreground: null };
}

function compositedColor(value: string, background: RGB): RGB {
  if (value.startsWith("#")) return rgb(value);
  const [r, g, b, alpha] = value.slice(5, -1).split(",").map(Number);
  return mix(background, [r, g, b], alpha);
}

export function resolveModePalette(selection: ModeColors, dark: boolean): Palette | null {
  const base = resolvePalette(selection.colorway, dark, selection.primary);
  if (selection.background === null && selection.foreground === null) return base;

  const toward = dark ? WHITE : BLACK;
  const away = dark ? BLACK : WHITE;
  const background = normalizePrimary(selection.background);
  const foreground = normalizePrimary(selection.foreground);
  if ((selection.background !== null && !background) || (selection.foreground !== null && !foreground)) return null;
  const bg = rgb(background ?? base.bg);
  const tinted = (key: "bgDeep" | "panelAlt" | "panel" | "bgSoft" | "surface" | "surfaceStrong", amount: number, direction = toward) =>
    background ? hex(mix(bg, direction, amount)) : base[key];
  const bgDeep = tinted("bgDeep", 0.08, away);
  const panelAlt = tinted("panelAlt", 0.02);
  const panel = tinted("panel", 0.04);
  const bgSoft = tinted("bgSoft", 0.06);
  const surface = tinted("surface", 0.04);
  const surfaceStrong = tinted("surfaceStrong", 0.10);
  const panelRgb = rgb(panel);
  const backgrounds = [bg, rgb(bgDeep), rgb(panelAlt), panelRgb, rgb(bgSoft),
    compositedColor(surface, bg), compositedColor(surfaceStrong, bg),
    compositedColor(surface, panelRgb), compositedColor(surfaceStrong, panelRgb)];
  const readable = (text: RGB) => backgrounds.every(fill => contrast(text, fill) >= 4.5);
  if (!readable(toward) || (foreground !== null && !readable(rgb(foreground)))) return null;
  const adjusted = (key: keyof Palette, minimum?: number) => hex(legible(rgb(base[key]), toward, backgrounds, minimum));
  const accentBackgrounds = [...backgrounds, away];
  const accent = (key: "accent" | "accentStrong" | "accentAlt") => hex(legible(rgb(base[key]), toward, accentBackgrounds));
  return {
    ...base, bg: background ?? base.bg, bgDeep, panelAlt, panel, bgSoft, surface, surfaceStrong,
    fg: foreground ?? adjusted("fg"), muted: adjusted("muted"),
    danger: adjusted("danger"), success: adjusted("success"), warning: adjusted("warning"),
    accent: accent("accent"), accentStrong: accent("accentStrong"), accentAlt: accent("accentAlt"),
    onAccent: hex(away), ring: adjusted("ring", 3),
  };
}

export function resolveDisplayPalette(display: DisplayPreferences, dark: boolean): Palette {
  const slot = display.splitColors ? display.modeColors[dark ? "dark" : "light"] : null;
  return (slot && resolveModePalette(slot, dark)) || resolvePalette(display.colorway, dark, display.primary);
}

export function displayLogScale(display: DisplayPreferences): number {
  return FONT_SIZE_SCALES[display.logFontSize === "interface" ? display.fontSize : display.logFontSize];
}

export function paletteCssVariables(palette: Palette): Record<`--${string}`, string> {
  const result: Record<`--${string}`, string> = {};
  for (const key of Object.keys(darkColors) as (keyof Palette)[]) {
    const name = key.replace(/[A-Z]/g, letter => `-${letter.toLowerCase()}`);
    result[`--${name}`] = palette[key];
  }
  return result;
}

export function applyDisplayToRoot(root: HTMLElement, dark: boolean, display: DisplayPreferences, workbench = true): void {
  const slot = workbench && display.splitColors ? display.modeColors[dark ? "dark" : "light"] : null;
  root.dataset.theme = dark ? "dark" : "light";
  root.dataset.colorway = slot?.colorway ?? display.colorway;
  root.dataset.primary = slot?.primary ?? display.primary;
  root.dataset.fontSize = display.fontSize;
  root.dataset.surface = display.surface;
  if (workbench) {
    root.dataset.density = display.density;
    root.dataset.motion = display.motion;
    root.dataset.logFontSize = display.logFontSize;
    root.dataset.logFont = display.logFont;
    root.style.setProperty("--log-scale-relative", String(displayLogScale(display) / FONT_SIZE_SCALES[display.fontSize]));
  }
  const palette = workbench ? resolveDisplayPalette(display, dark) : resolvePalette(display.colorway, dark, display.primary);
  for (const [name, value] of Object.entries(paletteCssVariables(palette))) {
    root.style.setProperty(name, value);
  }
}

export const colors = darkColors;
export type ThemePreference = "system" | "light" | "dark";
export const THEME_STORAGE_KEY = "rescene-theme";
export const THEME_OPTIONS: { value: ThemePreference; label: string }[] = [
  { value: "system", label: "跟随系统" },
  { value: "light", label: "浅色" },
  { value: "dark", label: "深色" },
];
export function themePreference(value: unknown): ThemePreference {
  return value === "light" || value === "dark" ? value : "system";
}

export const spacing = {
  xs: 4,
  sm: 8,
  md: 12,
  lg: 16,
  xl: 24,
  "2xl": 32,
  "3xl": 48,
} as const;

export const radius = {
  none: 0,
  sm: 6,
  md: 8,
  lg: 12,
  xl: 16,
  full: 999,
} as const;

export const fontSize = {
  eyebrow: 12,
  label: 12,
  small: 13,
  body: 14,
  lead: 16,
  title: 18,
  heading: 22,
  display: 32,
} as const;

export type Colors = typeof colors;
export type Spacing = typeof spacing;
export type Radius = typeof radius;
export type FontSize = typeof fontSize;

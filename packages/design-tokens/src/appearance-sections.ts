import { colorwayPrimary, DEFAULT_PRIMARY, normalizePrimary, resolveModePalette, type ModeColors, type Palette } from "./tokens";

export const APPEARANCE_SECTIONS = [
  { id: "mode", label: "外观模式", keywords: ["主题", "跟随系统", "浅色", "深色"], advanced: false },
  { id: "colors", label: "配色", keywords: ["预设", "强调色", "主色", "背景色", "文字色", "分别设置"], advanced: false },
  { id: "layout", label: "字号与布局", keywords: ["字体", "界面字号", "密度", "面板"], advanced: false },
  { id: "logs", label: "运行日志", keywords: ["等宽", "日志字号"], advanced: true },
  { id: "motion", label: "减少动态效果", keywords: ["动效", "动画"], advanced: true },
  { id: "reset", label: "恢复默认外观", keywords: ["重置"], advanced: true },
] as const;
export type AppearanceSectionId = (typeof APPEARANCE_SECTIONS)[number]["id"];

export function appearanceSection(value: unknown) {
  return APPEARANCE_SECTIONS.find(section => section.id === value);
}

export function matchesSetting(query: string, ...labels: readonly string[]): boolean {
  const needle = query.trim().toLowerCase();
  return labels.some(label => label.toLowerCase().includes(needle));
}

export const FONT_SIZE_OPTIONS = [
  { value: "standard", label: "100%" }, { value: "large", label: "115%" }, { value: "extra-large", label: "130%" },
] as const;
export const DENSITY_OPTIONS = [{ value: "comfortable", label: "舒适" }, { value: "compact", label: "紧凑" }] as const;
export const PANEL_OPTIONS = [{ value: "auto", label: "跟随设备" }, { value: "solid", label: "实色" }] as const;
export const LOG_FONT_SIZE_OPTIONS = [{ value: "interface", label: "跟随界面" }, ...FONT_SIZE_OPTIONS] as const;
export const LOG_FONT_OPTIONS = [{ value: "monospace", label: "等宽" }, { value: "interface", label: "跟随界面" }] as const;
export const MOTION_OPTIONS = [{ value: "system", label: "跟随系统" }, { value: "reduce", label: "减少动态效果" }] as const;

export const DISPLAY_COPY = {
  search: "搜索设置",
  noResults: "没有匹配的设置",
  split: "分别设置浅色和深色",
  inherit: "跟随统一配色",
  apply: "应用配色",
  invalidHex: "请输入 6 位十六进制颜色",
  lowContrast: "此配色对比度不足，请调亮文字或调整背景",
  reset: "只重置此设备外观，不影响项目、任务和登录",
} as const;

export type ColorDraft = { primary: string; background: string; foreground: string };

export function colorDraft(selection: ModeColors): ColorDraft {
  return {
    primary: colorwayPrimary(selection.colorway, selection.primary),
    background: selection.background ?? "",
    foreground: selection.foreground ?? "",
  };
}

export function parseColorDraft(draft: ColorDraft, selection: ModeColors, mode: "light" | "dark" | null):
  { colors: ModeColors; palette: Palette } | { error: typeof DISPLAY_COPY.invalidHex | typeof DISPLAY_COPY.lowContrast } {
  const primary = normalizePrimary(draft.primary);
  const background = mode ? normalizePrimary(draft.background) : null;
  const foreground = mode ? normalizePrimary(draft.foreground) : null;
  if ((!primary && draft.primary.trim()) || (mode && ((!background && draft.background.trim()) || (!foreground && draft.foreground.trim())))) {
    return { error: DISPLAY_COPY.invalidHex };
  }
  const colorway = primary && primary !== colorwayPrimary(selection.colorway, selection.primary) ? "custom" : selection.colorway;
  const colors: ModeColors = {
    colorway,
    primary: colorway === "custom" ? primary ?? DEFAULT_PRIMARY : selection.primary,
    background,
    foreground,
  };
  const palette = resolveModePalette(colors, mode === "dark");
  return palette ? { colors, palette } : { error: DISPLAY_COPY.lowContrast };
}

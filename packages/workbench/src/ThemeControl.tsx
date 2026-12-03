"use client";

import {
  COLORWAY_OPTIONS, DENSITY_OPTIONS, DISPLAY_COPY, DISPLAY_STORAGE_KEY, FONT_SIZE_OPTIONS,
  LOG_FONT_OPTIONS, LOG_FONT_SIZE_OPTIONS, MOTION_OPTIONS, PANEL_OPTIONS, THEME_OPTIONS, THEME_STORAGE_KEY,
  appearanceSection, colorDraft, displayPreferences, modeColorsForDisplay, parseColorDraft, resolveDisplayPalette, resolveModePalette,
  type AppearanceMode, type AppearanceSectionId, type ColorDraft, type DisplayPreferences, type ModeColors, type Palette, type ThemePreference,
} from "@rescene/design-tokens";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";

export type AppearanceSelection = { preference: ThemePreference; display: DisplayPreferences };
export type AppearanceTarget = { id: AppearanceSectionId };
export type ThemeControlProps = AppearanceSelection & {
  dark: boolean;
  target: AppearanceTarget | null;
  onChange: (next: AppearanceSelection) => void;
};

function AppearanceGroup({ id, children }: { id: AppearanceSectionId; children: ReactNode }) {
  return <section className="appearance-group">
    <h2 data-appearance-section={id} tabIndex={-1}>{appearanceSection(id)?.label}</h2>
    {children}
  </section>;
}

function AppearanceSelect<T extends string>({ label, value, options, onChange }: {
  label: string; value: T; options: readonly { value: T; label: string }[]; onChange: (value: T) => void;
}) {
  return <label className="appearance-row">
    <span>{label}</span>
    <select value={value} onChange={(event) => {
      const option = options.find(item => item.value === event.currentTarget.value);
      if (option) onChange(option.value);
    }}>
      {options.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
    </select>
  </label>;
}

function PaletteSample({ palette, label }: { palette: Palette; label?: string }) {
  return <span className="palette-sample" style={{ background: palette.bg, color: palette.fg, borderColor: palette.border }}>
    <span className="palette-sample-copy" style={{ background: palette.panel }}>{label ?? "场景"}</span>
    <span className="palette-sample-action" style={{ background: palette.accent, color: palette.onAccent }}>{label ? "主操作" : ""}</span>
  </span>;
}

function ColorEditor({ dark, display, light, night, onChange }: {
  dark: boolean; display: DisplayPreferences; light: Palette; night: Palette; onChange: (display: DisplayPreferences) => void;
}) {
  const [editMode, setEditMode] = useState<AppearanceMode>(dark ? "dark" : "light");
  const [draft, setDraft] = useState<ColorDraft | null>(null);
  const [error, setError] = useState("");
  const editor = useRef<HTMLDivElement>(null);
  const slot = display.splitColors ? editMode : null;
  const selection = modeColorsForDisplay(display, slot === "dark");
  const values = draft ?? colorDraft(selection);
  const parsed = draft && parseColorDraft(draft, selection, slot);
  const preview = parsed && "palette" in parsed ? parsed : null;
  const lightSample = preview && slot !== "dark" ? preview.palette : light;
  const darkSample = preview && slot !== "light"
    ? slot === "dark" ? preview.palette : resolveModePalette(preview.colors, true) ?? night
    : night;
  const dirty = Boolean(draft || error);
  const clearDraft = () => { setDraft(null); setError(""); };
  useEffect(() => {
    if (!dirty) return;
    const discardOutside = (event: PointerEvent) => {
      if (event.target instanceof Node && !editor.current?.contains(event.target)) {
        setDraft(null);
        setError("");
      }
    };
    document.addEventListener("pointerdown", discardOutside, true);
    return () => document.removeEventListener("pointerdown", discardOutside, true);
  }, [dirty]);
  const commit = (colors: ModeColors) => {
    onChange(slot ? { ...display, modeColors: { ...display.modeColors, [slot]: colors } }
      : { ...display, colorway: colors.colorway, primary: colors.primary });
    clearDraft();
  };
  const renderInput = (key: keyof ColorDraft, label: string, placeholder: string) => <label className="appearance-row" key={key}>
    <span>{label}</span>
    <input className="appearance-hex" value={values[key]} placeholder={placeholder} spellCheck={false} autoComplete="off"
      onChange={(event) => { setDraft({ ...values, [key]: event.target.value }); setError(""); }} />
  </label>;

  return <div ref={editor} onBlur={(event) => {
    if (event.relatedTarget instanceof Node && !event.currentTarget.contains(event.relatedTarget)) clearDraft();
  }}>
    <label className="appearance-row">
      <span>{DISPLAY_COPY.split}</span>
      <input type="checkbox" checked={display.splitColors} onChange={(event) => {
        const enabled = event.target.checked;
        if (enabled) setEditMode(dark ? "dark" : "light");
        clearDraft();
        onChange({ ...display, splitColors: enabled });
      }} />
    </label>
    {slot && <div className="appearance-row">
      <span>编辑配色</span>
      <div className="appearance-target" role="group" aria-label="编辑配色">
        {THEME_OPTIONS.filter(option => option.value !== "system").map(option => <button key={option.value}
          type="button" aria-pressed={slot === option.value} onClick={() => { setEditMode(option.value as AppearanceMode); clearDraft(); }}>
          {option.label}
        </button>)}
      </div>
    </div>}
    <AppearanceSelect label="配色预设" value={selection.colorway} options={COLORWAY_OPTIONS} onChange={(colorway) => {
      const next = { ...selection, colorway };
      if (!resolveModePalette(next, slot === "dark")) { setError(DISPLAY_COPY.lowContrast); return; }
      commit(next);
    }} />
    {(slot || selection.colorway === "custom") && <form className="appearance-editor" onSubmit={(event) => {
      event.preventDefault();
      const result = parseColorDraft(values, selection, slot);
      if ("error" in result) { setError(result.error); return; }
      commit(result.colors);
    }}>
      {renderInput("primary", "自定主色", "#1D4ED8")}
      {slot && renderInput("background", "背景色", "跟随预设")}
      {slot && renderInput("foreground", "文字色", "跟随预设")}
      <div className="appearance-editor-actions">
        <button type="submit" className="primary">{DISPLAY_COPY.apply}</button>
        {draft && <button type="button" onClick={clearDraft}>取消编辑</button>}
        {slot && <button type="button" disabled={!display.modeColors[slot]} onClick={() => {
          onChange({ ...display, modeColors: { ...display.modeColors, [slot]: null } });
          clearDraft();
        }}>{DISPLAY_COPY.inherit}</button>}
      </div>
    </form>}
    <div className="appearance-samples" aria-label="配色预览">
      <PaletteSample palette={lightSample} label="浅色预览" />
      <PaletteSample palette={darkSample} label="深色预览" />
    </div>
    {error && <p className="error" role="alert">{error}</p>}
  </div>;
}

/** Edits device preferences without remounting the signed-in workspace. */
export function ThemeControl({ preference, display, dark, target, onChange }: ThemeControlProps) {
  const [storageError, setStorageError] = useState(false);
  const [advanced, setAdvanced] = useState(() => Boolean(appearanceSection(target?.id)?.advanced));
  const [confirmReset, setConfirmReset] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const resetButton = useRef<HTMLButtonElement>(null);
  const pendingTarget = useRef<AppearanceTarget | null>(null);
  const [light, night] = useMemo(() => [resolveDisplayPalette(display, false), resolveDisplayPalette(display, true)], [display]);

  useEffect(() => {
    pendingTarget.current = target;
    if (!target) { setAdvanced(false); setConfirmReset(false); }
    else if (appearanceSection(target.id)?.advanced) setAdvanced(true);
  }, [target]);
  useEffect(() => {
    if (!target || pendingTarget.current !== target) return;
    const heading = root.current?.querySelector<HTMLElement>(`[data-appearance-section="${target.id}"]`);
    if (!heading) return;
    const frame = requestAnimationFrame(() => {
      pendingTarget.current = null;
      heading.scrollIntoView?.({ block: "start" });
      heading.focus({ preventScroll: true });
    });
    return () => cancelAnimationFrame(frame);
  }, [target, advanced]);

  const dismissReset = () => {
    setConfirmReset(false);
    resetButton.current?.focus();
  };

  const apply = (nextPreference: ThemePreference, nextDisplay: DisplayPreferences) => {
    onChange({ preference: nextPreference, display: nextDisplay });
    try {
      localStorage.setItem(THEME_STORAGE_KEY, nextPreference);
      localStorage.setItem(DISPLAY_STORAGE_KEY, JSON.stringify(nextDisplay));
      setStorageError(false);
    } catch {
      setStorageError(true);
    }
  };

  const changeDisplay = (next: DisplayPreferences) => apply(preference, next);
  return <div className="appearance-controls" ref={root}>
    <AppearanceGroup id="mode">
      <fieldset className="appearance-row appearance-mode-row" aria-label="外观模式">
        <span aria-hidden="true">主题</span>
        <div className="appearance-modes">
          {THEME_OPTIONS.map(option => <label key={option.value} className="appearance-mode">
            <input type="radio" name="appearance-mode" value={option.value} checked={preference === option.value}
              onChange={() => apply(option.value, display)} />
            <span className="appearance-mode-samples" aria-hidden="true">
              {option.value !== "dark" && <PaletteSample palette={light} />}
              {option.value !== "light" && <PaletteSample palette={night} />}
            </span>
            {option.label}
          </label>)}
        </div>
      </fieldset>
    </AppearanceGroup>
    <AppearanceGroup id="colors">
      <ColorEditor dark={dark} display={display}
        light={light} night={night} onChange={changeDisplay} />
    </AppearanceGroup>
    <AppearanceGroup id="layout">
      <AppearanceSelect label="界面字号" options={FONT_SIZE_OPTIONS} value={display.fontSize} onChange={fontSize => changeDisplay({ ...display, fontSize })} />
      <AppearanceSelect label="布局密度" options={DENSITY_OPTIONS} value={display.density} onChange={density => changeDisplay({ ...display, density })} />
      <AppearanceSelect label="面板效果" options={PANEL_OPTIONS} value={display.surface} onChange={surface => changeDisplay({ ...display, surface })} />
    </AppearanceGroup>
    <button type="button" className="appearance-advanced" aria-expanded={advanced} aria-controls="appearance-advanced-panel"
      onClick={() => { setAdvanced(!advanced); setConfirmReset(false); }}>高级设置 <span aria-hidden="true">{advanced ? "▾" : "▸"}</span></button>
    {advanced && <div className="appearance-advanced-panel" id="appearance-advanced-panel">
      <AppearanceGroup id="logs">
        <AppearanceSelect label="日志字号" options={LOG_FONT_SIZE_OPTIONS} value={display.logFontSize} onChange={logFontSize => changeDisplay({ ...display, logFontSize })} />
        <AppearanceSelect label="日志字体" options={LOG_FONT_OPTIONS} value={display.logFont} onChange={logFont => changeDisplay({ ...display, logFont })} />
      </AppearanceGroup>
      <AppearanceGroup id="motion">
        <AppearanceSelect label="动态效果" options={MOTION_OPTIONS} value={display.motion} onChange={motion => changeDisplay({ ...display, motion })} />
      </AppearanceGroup>
      <AppearanceGroup id="reset">
        <div className="appearance-row">
          <p className="muted">{DISPLAY_COPY.reset}。</p>
          <button ref={resetButton} type="button" aria-expanded={confirmReset} onClick={() => setConfirmReset(!confirmReset)}>恢复默认外观</button>
        </div>
        {confirmReset && <div className="appearance-editor-actions" role="group" aria-label="确认恢复默认外观">
          <button type="button" onClick={dismissReset}>取消</button>
          <button type="button" className="primary" onClick={() => {
            dismissReset();
            apply("system", displayPreferences(null));
          }}>确认重置</button>
        </div>}
      </AppearanceGroup>
    </div>}
    {storageError && <p className="muted" role="status">未能保存到此设备；本次运行中的外观仍然有效。</p>}
  </div>;
}

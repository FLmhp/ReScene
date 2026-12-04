import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";
import ts from "typescript";

const source = readFileSync(new URL("../packages/design-tokens/src/tokens.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const tokens = {};
runInNewContext(`(function(exports){${compiled}\n})(exports)`, { exports: tokens });
const ratio = (a, b) => {
  const luminance = color => {
    const c = [1, 3, 5].map(i => parseInt(color.slice(i, i + 2), 16) / 255).map(x => x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4);
    return c[0] * 0.2126 + c[1] * 0.7152 + c[2] * 0.0722;
  };
  const x = luminance(a), y = luminance(b);
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
};

test("generated palettes preserve contrast and endpoints", () => {
  for (const color of ["#9E3150", "#B3483D", "#915A35", "#28536B", "#1D4ED8", "#047857", "#B45309", "#B91C1C", "#000000", "#FFFFFF", "#FFFF00", "#0000FF", "#808080"]) {
    for (const dark of [false, true]) {
      const palette = tokens.deriveMonochromePalette(color, dark);
      const backgrounds = ["bg", "bgDeep", "bgSoft", "panel", "panelAlt", "surface", "surfaceStrong"];
      for (const foreground of ["fg", "muted", "accent", "accentStrong", "accentAlt"]) {
        for (const background of backgrounds) assert.ok(ratio(palette[foreground], palette[background]) >= 4.5, `${color} ${dark} ${foreground}/${background}`);
      }
      for (const accent of ["accent", "accentStrong", "accentAlt"]) assert.ok(ratio(palette[accent], palette.onAccent) >= 4.5);
    }
  }
  const palette = tokens.deriveMonochromePalette("#28536B", false);
  assert.equal(palette.bgSoft, "#FBFCFC");
  assert.equal(palette.bgDeep, "#DFE5E9");
  assert.equal(tokens.resolvePalette("jade", false).bg, "#F8FAFC");
  assert.equal(tokens.resolvePalette("ultramarine", true).accent, "#93B4FF");
  assert.equal(tokens.resolvePalette("zinc", false).accent, "#18181B");
  assert.equal(tokens.resolvePalette("zinc", true).bg, "#09090B");
  assert.equal(tokens.resolvePalette("ink", false).fg, "#0F172A");
});

test("defaults are system plus zinc and every colourway name is four characters", () => {
  assert.equal(tokens.themePreference(null), "system");
  assert.equal(tokens.themePreference("sepia"), "system");
  assert.equal(tokens.displayPreferences(null).colorway, "zinc");
  assert.equal(tokens.displayPreferences({ colorway: "unknown" }).colorway, "zinc");
  assert.equal(tokens.displayPreferences({}, "legacy").colorway, "zinc");
  assert.equal(tokens.colorwayPreference("ink"), "ink");
  for (const option of tokens.COLORWAY_OPTIONS) {
    assert.equal([...option.label].length, 4, `${option.value} label must be four characters`);
  }
  const samples = tokens.COLORWAY_OPTIONS.filter(option => option.value !== "custom").map(option => tokens.colorwayPrimary(option.value));
  assert.equal(new Set(samples).size, samples.length, "each colourway previews a distinct primary");
  assert.equal(tokens.colorwayPrimary("custom", "#aa405c"), "#AA405C");
  assert.equal(tokens.colorwayPrimary("custom", "bad"), tokens.DEFAULT_PRIMARY);
  assert.equal(tokens.colorwayPrimary("jade"), "#047857");
});

test("display storage values are independently normalized", () => {
  for (const input of ["##112233", "red", "#abcd", "#112233url()", null]) assert.equal(tokens.normalizePrimary(input), null);
  assert.equal(tokens.normalizePrimary(" aa405c "), "#AA405C");
  assert.equal(tokens.displayPreferences("invalid", "ultramarine").colorway, "ultramarine");
  const display = tokens.displayPreferences({ colorway: "custom", primary: "bad", fontSize: "large", surface: "solid" });
  assert.equal(display.primary, "#1D4ED8");
  assert.equal(display.colorway, "custom");
  assert.equal(display.fontSize, "large");
  assert.equal(display.surface, "solid");
});

test("split colors preserve inactive slots, inherit missing ones, and discard only low-contrast overrides", () => {
  const raw = {
    splitColors: true, colorway: "ink", density: "compact", motion: "reduce", logFontSize: "standard",
    logFont: "interface", fontSize: "extra-large",
    modeColors: {
      light: { colorway: "jade", primary: "fffF00", background: "#ffffee", foreground: "#202020" },
      dark: { colorway: "custom", primary: "#aa405c", background: "#eeeEEE", foreground: "#ababab" },
    },
  };
  const display = tokens.displayPreferences(JSON.stringify(raw));
  assert.equal(tokens.resolveDisplayPalette(display, false).bg, "#FFFFEE");
  assert.equal(tokens.resolveDisplayPalette(display, false).fg, "#202020");
  assert.equal(display.modeColors.dark.background, null);
  assert.equal(display.modeColors.dark.foreground, null);
  assert.equal(display.modeColors.dark.colorway, "custom");
  assert.equal(display.modeColors.dark.primary, "#AA405C");
  assert.equal(display.density, "compact");
  assert.equal(display.motion, "reduce");
  assert.equal(display.logFont, "interface");
  display.splitColors = false;
  assert.equal(tokens.resolveDisplayPalette(display, false), tokens.resolvePalette("ink", false));
  display.splitColors = true;
  assert.equal(tokens.resolveDisplayPalette(display, false).fg, "#202020");
  display.modeColors.light = null;
  assert.equal(tokens.modeColorsForDisplay(display, false).colorway, "ink");
  assert.equal(tokens.displayPreferences('"jade"', "ink").colorway, "jade");
  const invalid = tokens.displayPreferences({ splitColors: "yes", density: "tight", motion: "full", logFontSize: 13, logFont: "serif" });
  assert.equal(invalid.splitColors, false);
  assert.equal(invalid.density, "comfortable");
  assert.equal(invalid.motion, "system");
  assert.equal(invalid.logFontSize, "interface");
  assert.equal(invalid.logFont, "monospace");
});

test("custom backgrounds and foregrounds stay legible without recoloring the viewer", () => {
  for (const [dark, bg] of [[true, "#544739"], [false, "#ADB5BA"]]) {
    const selection = { colorway: "custom", primary: "#FFD811", background: bg, foreground: null };
    const palette = tokens.resolveModePalette(selection, dark);
    assert.equal(palette.bg, bg);
    assert.equal(palette.canvas, "#070A0F");
    for (const fill of [palette.bg, palette.bgDeep, palette.bgSoft, palette.panel, palette.panelAlt, palette.surface, palette.surfaceStrong]) {
      for (const fg of [palette.fg, palette.muted, palette.danger, palette.success, palette.warning, palette.accent, palette.accentStrong, palette.accentAlt]) {
        assert.ok(ratio(fg, fill) >= 4.5, `${fg} on ${fill}`);
      }
      assert.ok(ratio(palette.ring, fill) >= 3);
    }
    for (const button of [palette.accent, palette.accentStrong, palette.accentAlt]) assert.ok(ratio(palette.onAccent, button) >= 4.5);
    assert.equal(tokens.resolveModePalette({ ...selection, foreground: bg }, dark), null);
  }
  assert.equal(tokens.resolveModePalette({ colorway: "jade", primary: "#000000", background: "#eee", foreground: null }, true), null);
  assert.equal(tokens.resolveModePalette({ colorway: "jade", primary: "#000000", background: null, foreground: "#FFFFFF" }, true).fg, "#FFFFFF");
  assert.equal(tokens.resolveModePalette({ colorway: "jade", primary: "#000000", background: "#828282", foreground: null }, true), null);
});

test("an independent log size cancels rather than multiplies the root font scale", () => {
  const variables = new Map();
  const root = { dataset: {}, style: { setProperty: (name, value) => variables.set(name, value) } };
  const display = tokens.displayPreferences({ fontSize: "extra-large", logFontSize: "large", logFont: "interface" });
  tokens.applyDisplayToRoot(root, false, display);
  assert.equal(root.dataset.logFontSize, "large");
  assert.equal(root.dataset.logFont, "interface");
  assert.ok(Math.abs(+variables.get("--log-scale-relative") * 1.3 - 1.15) < 1e-8);
  tokens.applyDisplayToRoot(root, true, { ...display, logFontSize: "interface" });
  assert.equal(variables.get("--log-scale-relative"), "1");
});

test("workbench boots with OS appearance even with a credential, stored colors, and a URL override", () => {
  const bootstrap = readFileSync(new URL("../apps/web/public/theme-init.js", import.meta.url), "utf8");
  assert.equal(bootstrap, readFileSync(new URL("../apps/desktop/public/theme-init.js", import.meta.url), "utf8"));
  const root = { dataset: {}, style: { setProperty() {} } };
  let listener;
  let storageReads = 0;
  const storage = { "rescene-token": "expired-credential", "rescene-theme": "light", "rescene-colorway": "ink" };
  runInNewContext(bootstrap, {
    document: { documentElement: root },
    location: { pathname: "/", search: "?theme=light" },
    URLSearchParams,
    localStorage: { getItem(key) { storageReads++; return storage[key] ?? null; } },
    matchMedia: () => ({ matches: true, addEventListener(_event, fn) { listener = fn; } }),
  });
  assert.equal(storageReads, 0);
  assert.equal(root.dataset.themePreference, "system");
  assert.equal(root.dataset.theme, "dark");
  assert.equal(root.dataset.colorway, "zinc");
  listener({ matches: false });
  assert.equal(root.dataset.theme, "light");
  assert.equal(root.dataset.colorway, "zinc");
  root.dataset.appearanceOwner = "workbench";
  const display = tokens.displayPreferences({ splitColors: true, modeColors: {
    light: { colorway: "ink", background: "#FFFFFF" }, dark: { colorway: "jade", background: "#112233" },
  } });
  tokens.applyDisplayToRoot(root, false, display);
  listener({ matches: true });
  assert.equal(root.dataset.theme, "light");
  assert.equal(root.dataset.colorway, "ink");
  tokens.applyDisplayToRoot(root, true, display);
  assert.equal(root.dataset.colorway, "jade");
});

test("standalone viewer and share still honor their independent appearance parameters", () => {
  const bootstrap = readFileSync(new URL("../apps/web/public/theme-init.js", import.meta.url), "utf8");
  const run = (pathname, search, storage) => {
    const root = { dataset: {}, style: { setProperty() {} } };
    let listener;
    runInNewContext(bootstrap, {
      document: { documentElement: root }, location: { pathname, search }, URLSearchParams,
      localStorage: { getItem(key) { if (storage === null) throw Error("blocked"); return storage[key] ?? null; } },
      matchMedia: () => ({ matches: false, addEventListener(_event, fn) { listener = fn; } }),
    });
    return { root, change: matches => listener({ matches }) };
  };
  const viewer = run("/viewer", "?theme=dark", {
    "rescene-theme": "light", "rescene-colorway": "ink",
    "rescene-display": JSON.stringify({ splitColors: true, density: "compact", modeColors: { dark: { colorway: "jade", background: "#112233" } } }),
  });
  viewer.change(false);
  assert.equal(viewer.root.dataset.theme, "dark");
  assert.equal(viewer.root.dataset.colorway, "ink");
  assert.equal(viewer.root.dataset.density, undefined);
  const share = run("/share/example", "", null);
  share.root.dataset.colorway = "custom";
  share.root.dataset.primary = "#AA405C";
  share.change(true);
  assert.equal(share.root.dataset.theme, "dark");
  assert.equal(share.root.dataset.primary, "#AA405C");
  assert.equal(share.root.dataset.colorway, "custom");
});

test("site and viewer controls keep a 44px touch target", () => {
  const css = path => readFileSync(new URL(`../${path}`, import.meta.url), "utf8");
  // Every block that sizes the control must reach 44px, so a base rule cannot hide behind a coarse-pointer override.
  const sizes = (source, selector) => [...source.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(match => match[1].split(",").some(part => part.trim().split("\n").pop().trim() === selector))
    .flatMap(match => [...match[2].matchAll(/(?:^|[;\s])(width|height|min-width|min-height)\s*:\s*(\d+)px/g)].map(size => [size[1], Number(size[2])]));
  const controls = [
    ["apps/site/src/tokens.css", ".theme-switch"],
    ["apps/site/src/index.css", ".hero-toolbar button"],
    ["apps/site/src/index.css", ".nav__link"],
  ];
  for (const [file, selector] of controls) {
    const found = sizes(css(file), selector);
    assert.ok(found.length > 0, `${file} ${selector} declares no size`);
    for (const [property, value] of found) assert.ok(value >= 44, `${file} ${selector} ${property}: ${value}px`);
  }
});

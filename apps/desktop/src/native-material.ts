import { isTauri } from "@tauri-apps/api/core";
import { Effect, EffectState, getCurrentWindow, type Effects } from "@tauri-apps/api/window";

/**
 * Ask the OS compositor for a native material behind the window. Only enabled
 * when the effect reports success, so an unsupported Windows build, macOS, or
 * Linux keeps the opaque first-paint background instead of a blank window.
 */
async function applyNativeMaterial(): Promise<void> {
  if (!isTauri()) return;

  const userAgent = navigator.userAgent;
  const effects: Effects | null = userAgent.includes("Windows")
    ? { effects: [Effect.Mica] }
    : userAgent.includes("Mac")
      ? { effects: [Effect.Sidebar], state: EffectState.FollowsWindowActiveState }
      : null;
  if (!effects) return;

  const appWindow = getCurrentWindow();
  try {
    await appWindow.setEffects(effects);
  } catch {
    // Unsupported composition keeps the default opaque window; do not retry.
    return;
  }
  document.documentElement.dataset.material = "native";

  // Keep the native window appearance in step with the in-app theme choice.
  // `system` hands control back to the OS material.
  const syncTheme = () => {
    const preference = document.documentElement.dataset.themePreference;
    const theme = preference === "light" || preference === "dark" ? preference : null;
    void appWindow.setTheme(theme).catch(() => {});
  };
  syncTheme();
  new MutationObserver(syncTheme).observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["data-theme-preference"],
  });
}

let started = false;

export function enableNativeMaterial(): Promise<void> {
  if (started) return Promise.resolve();
  started = true;
  return applyNativeMaterial();
}

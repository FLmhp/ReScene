/// <reference types="vite/client" />

/** Injected from the repository VERSION file by vite.config.ts. */
declare const __RESCENE_VERSION__: string;

interface ImportMetaEnv {
  readonly VITE_API_URL?: string;
  readonly VITE_WEB_URL?: string;
}

interface Window {
  __TAURI_INTERNALS__?: unknown;
}

import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// pnpm runs the build script from apps/desktop, so VERSION stays the single source of truth.
const appVersion = readFileSync(resolve(process.cwd(), "../../VERSION"), "utf8").trim();

export default defineConfig({
  define: { __RESCENE_VERSION__: JSON.stringify(appVersion) },
  plugins: [react()],
  clearScreen: false,
  server: {
    port: 1420,
    strictPort: true,
    // Rust artifacts are locked while `tauri dev` compiles; watching them crashes Vite on Windows.
    watch: { ignored: ["**/src-tauri/**"] },
  },
});

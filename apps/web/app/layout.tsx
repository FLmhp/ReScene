import type { Metadata } from "next";
import "@rescene/design-tokens/web.css";
import "@rescene/viewer/viewer.css";
import "@rescene/workbench/workbench.css";
import "@rescene/workbench/startup.css";
import "./globals.css";

import { API_BASE } from "./env";

export const metadata: Metadata = {
  title: "ReScene · 三维重建工作台",
  description: "ReScene 工作台：上传素材、提交重建、检查与分享三维场景。",
};

/**
 * Connect to the API origin while the document is still parsing. A relative or
 * malformed base URL yields "", which omits both hints instead of guessing a host.
 */
function apiOrigin(base: string): string {
  try {
    const parsed = new URL(base);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.origin : "";
  } catch {
    return "";
  }
}

const API_ORIGIN = apiOrigin(API_BASE);

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="zh-CN" suppressHydrationWarning>
      <head>
        <script src="/theme-init.js" />
        {API_ORIGIN ? <link rel="preconnect" href={API_ORIGIN} crossOrigin="anonymous" /> : null}
        {API_ORIGIN ? <link rel="dns-prefetch" href={API_ORIGIN} /> : null}
      </head>
      <body>{children}</body>
    </html>
  );
}

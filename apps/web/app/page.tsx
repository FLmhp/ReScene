"use client";

import { ResceneClient } from "@rescene/api-client";
import type { ProgressReporter, UploadAdapter, UploadRequest, UploadResult } from "@rescene/uploader";
import dynamic from "next/dynamic";
import { Workbench, type KeyValueStore, type WorkbenchViewerProps } from "@rescene/workbench";
import { useState, type ComponentType } from "react";

import { API_BASE as API, APP_VERSION, WEB_BASE } from "./env";

// next/dynamic resolves React through pnpm's hoisted @types/react, which can be the Taro
// copy. Erase the viewer's React identity at this boundary and restore the app's own
// component contract afterwards, so two React type sets never meet inside next/dynamic.
const loadViewer = () =>
  import("@rescene/viewer").then((module) => module.Viewer as unknown as never);

const Viewer = dynamic(loadViewer, {
  ssr: false,
}) as unknown as ComponentType<WorkbenchViewerProps>;

const tokenStore: KeyValueStore = {
  get: (key) => (typeof window === "undefined" ? null : window.localStorage.getItem(key)),
  set: (key, value) => window.localStorage.setItem(key, value),
  remove: (key) => window.localStorage.removeItem(key),
};

/**
 * ali-oss and hash-wasm are only needed once a file is actually selected. Type-only
 * imports keep them out of the first-load graph; the runtime import stays behind the
 * first `upload()` call. A rejected import is dropped from the cache so a transient
 * chunk failure can be retried instead of wedging every later upload.
 */
function createLazyUploader(client: ResceneClient): UploadAdapter {
  let adapter: Promise<UploadAdapter> | null = null;
  const load = (): Promise<UploadAdapter> =>
    (adapter ??= import("@rescene/uploader/web").then((module) => module.createWebUploader(client)));
  return {
    async upload(request: UploadRequest, onProgress: ProgressReporter): Promise<UploadResult> {
      const pending = load();
      let target: UploadAdapter;
      try {
        target = await pending;
      } catch (error) {
        if (adapter === pending) adapter = null;
        throw error;
      }
      return target.upload(request, onProgress);
    },
  };
}

export default function Page() {
  const [client] = useState(() => new ResceneClient(API));
  const [uploader] = useState(() => createLazyUploader(client));
  const [webBaseUrl] = useState(
    () => WEB_BASE || (typeof window === "undefined" ? "" : window.location.origin),
  );
  return (
    <>
      <noscript className="startup-noscript">
        <p>请启用 JavaScript 后重新加载。</p>
      </noscript>
      <Workbench
        client={client}
        uploader={uploader}
        viewer={Viewer}
        tokenStore={tokenStore}
        webBaseUrl={webBaseUrl}
        platform="web"
        appVersion={APP_VERSION}
      />
    </>
  );
}

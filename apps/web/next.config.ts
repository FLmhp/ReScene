import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import type { NextConfig } from "next";

// pnpm runs the build script from apps/web, so VERSION stays the single source of truth.
const appVersion = readFileSync(resolve(process.cwd(), "../../VERSION"), "utf8").trim();

const config: NextConfig = {
  env: { NEXT_PUBLIC_RESCENE_VERSION: appVersion },
  output: "standalone",
  serverExternalPackages: ["ali-oss"],
  transpilePackages: [
    "@rescene/api-client",
    "@rescene/design-tokens",
    "@rescene/schemas",
    "@rescene/uploader",
    "@rescene/viewer",
    "@rescene/workbench",
  ],
};

export default config;

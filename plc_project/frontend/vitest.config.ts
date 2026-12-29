import { realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

// On Windows, if a parent runner spawns `npm`/`vitest` with a lowercase drive letter
// (e.g. `c:\...` while Node ESM / Vite resolve `C:\...`), Vitest 5's `fetchModule`
// normalizes module IDs to `cwd`'s drive letter (`/@id/c:/...`), bypassing
// `getCachedVitestImport` (`normalizedDistDir` uses `C:/...`) and loading a second
// copy of `vitest` without `runner`/`defaultSuite`. Normalize `cwd` before workers spawn.
const configDir = fileURLToPath(new URL(".", import.meta.url));
let rootDir = configDir;
if (process.platform === "win32") {
  try {
    const nativeCwd = realpathSync.native(process.cwd());
    if (nativeCwd !== process.cwd()) {
      process.chdir(nativeCwd);
    }
    rootDir = realpathSync.native(configDir);
  } catch {
    // Keep default root if realpath is unavailable
  }
}

export default defineConfig({
  root: rootDir,
  test: {
    environment: "node",
    // .tsx 也算：组件用 renderToStaticMarkup 断言，不需要 DOM；只收 .test.ts 会把它们静默漏掉。
    include: ["src/**/*.test.{ts,tsx}"],
  },
});

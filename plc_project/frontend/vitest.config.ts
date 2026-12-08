import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    environment: "node",
    // .tsx 也算：组件用 renderToStaticMarkup 断言，不需要 DOM；只收 .test.ts 会把它们静默漏掉。
    include: ["src/**/*.test.{ts,tsx}"],
  },
});

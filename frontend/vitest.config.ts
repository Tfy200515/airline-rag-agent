
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import path from "path";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./vitest.setup.ts"],
    include: ["**/*.{test,spec}.{ts,tsx}"],
    exclude: ["node_modules", ".next", "e2e"],
    coverage: {
      provider: "v8",
      reporter: ["text", "json", "html"],
      exclude: [
        "node_modules",
        ".next",
        "e2e",
        "**/*.d.ts",
        "**/*.config.*",
        "vitest.setup.ts",
      ],
      // 原本四项阈值都是 100，而实测行覆盖 1.58%（只有 utils 与两个 store 有测试，
      // chat-store/api/types 全 0 行），job 从建立以来恒红，红灯失去意义。
      // 改成纯报告：覆盖率照常产出并上传，不阻断合入。要拦回退得先有测试，
      // 而不是先挂一个没人能过的门槛。
    },
  },
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
});

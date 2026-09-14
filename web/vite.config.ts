import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "../src/my_agent/apps/web_dist",
    emptyOutDir: true,
  },
  server: {
    proxy: {
      "/health": "http://127.0.0.1:8000",
      "/v1": {
        target: "http://127.0.0.1:8000",
        ws: true,
      },
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: "./src/test-setup.ts",
  },
});

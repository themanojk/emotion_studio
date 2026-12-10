/// <reference types="vitest/config" />
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import path from "node:path";

import { defineConfig } from "vite";

// The API runs natively on 127.0.0.1:8000 (make api); the dev server proxies /api to it.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": path.resolve(import.meta.dirname, "./src") } },
  // a local tool: one ~600 kB bundle (React, Radix, TanStack) is fine; the clip page is split out
  build: { chunkSizeWarningLimit: 800 },
  server: {
    host: "127.0.0.1",
    port: 5173,
    // the API to send /api to (another one lets a second copy run beside your own)
    proxy: { "/api": process.env.EMOTION_CLIPS_API_URL ?? "http://127.0.0.1:8000" },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
  },
});

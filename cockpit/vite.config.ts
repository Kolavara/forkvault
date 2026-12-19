import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import type { Plugin } from "vite";
import { defineConfig } from "vitest/config";

// The FastAPI server (`forkvault serve`). The dev server proxies /api and /ws to it, so the app
// is same-origin in dev and in production (`forkvault serve` mounts cockpit/dist at /).
const API = process.env.FORKVAULT_API ?? "http://127.0.0.1:8765";

// Strict CSP for the built app only (Vite's dev server injects inline scripts for HMR).
// Everything is bundled locally: no CDN, no web fonts, no third-party origin of any kind.
const CSP = [
  "default-src 'none'",
  "script-src 'self'",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self' data:",
  "connect-src 'self' ws://127.0.0.1:* ws://localhost:*", // CSP cannot express IPv6 hosts; 'self' covers [::1]
  "base-uri 'none'",
  "form-action 'none'",
].join("; ");

function contentSecurityPolicy(): Plugin {
  return {
    name: "forkvault-csp",
    apply: "build",
    transformIndexHtml: () => [
      { tag: "meta", attrs: { "http-equiv": "Content-Security-Policy", content: CSP }, injectTo: "head-prepend" },
    ],
  };
}

export default defineConfig({
  plugins: [react(), tailwindcss(), contentSecurityPolicy()],
  server: {
    port: 5173, // allow-listed origin on the server (deps.DEV_ORIGINS): keep it fixed
    strictPort: true,
    proxy: {
      "/api": { target: API },
      "/ws": { target: API.replace(/^http/, "ws"), ws: true },
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    chunkSizeWarningLimit: 900,
  },
  test: {
    environment: "jsdom",
    setupFiles: ["src/test/setup.ts"],
    css: false,
    restoreMocks: true,
    testTimeout: 20000,
  },
});

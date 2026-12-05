import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// In development the page comes from Vite; its data and sign-in come from the Python API
// (see docs/web.md).
const API = "http://127.0.0.1:8100";
const proxy = { "/api": API, "/auth": API };

export default defineConfig({
  plugins: [react()],
  server: { proxy },
  preview: { proxy },
  build: {
    // Small fonts would otherwise be inlined as data: URLs, which the page's
    // Content-Security-Policy (font-src 'self') refuses.
    assetsInlineLimit: 0,
  },
});

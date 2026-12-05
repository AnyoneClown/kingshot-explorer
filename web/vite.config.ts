import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// In development the page comes from Vite and its data from the Python API (see docs/web.md).
const API = "http://127.0.0.1:8100";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: { "/api": API },
  },
  preview: {
    proxy: { "/api": API },
  },
  build: {
    // Small fonts would otherwise be inlined as data: URLs, which the page's
    // Content-Security-Policy (font-src 'self') refuses.
    assetsInlineLimit: 0,
  },
});

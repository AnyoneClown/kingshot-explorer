import { fileURLToPath } from "node:url";

import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// In development the page comes from Vite; its data and sign-in come from the Python API
// (see docs/web.md). KINGSHOT_API_URL points the page at an API on another port.
const API = process.env.KINGSHOT_API_URL ?? "http://127.0.0.1:8100";
// The Host header stays as the browser sent it: the API refuses a change whose Origin
// differs from its Host, and the short form ("/api": API) would rewrite Host to the API's.
const toApi = { target: API, changeOrigin: false };
const proxy = { "/api": toApi, "/auth": toApi };

// The calendar's event artwork lives in the repository's images/events, outside web/: the
// development server may read it (the build always can).
const EVENT_ART = fileURLToPath(new URL("../images/events", import.meta.url));

export default defineConfig({
  plugins: [react()],
  server: { proxy, fs: { allow: [".", EVENT_ART] } },
  preview: { proxy },
  build: {
    // Small fonts would otherwise be inlined as data: URLs, which the page's
    // Content-Security-Policy (font-src 'self') refuses.
    assetsInlineLimit: 0,
    rolldownOptions: {
      output: {
        codeSplitting: {
          // React and the router in a file of their own: it changes only when they are
          // upgraded, so browsers and Cloudflare keep it across deploys of the site.
          groups: [{ name: "react", test: /node_modules[\\/](react|react-dom|react-router|scheduler)[\\/]/ }],
        },
      },
    },
  },
});

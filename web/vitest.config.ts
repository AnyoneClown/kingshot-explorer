import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The site's tests: whole pages in a made-up browser (jsdom) over a made-up API (tests/site.tsx).
export default defineConfig({
  plugins: [react()],
  server: { fs: { allow: [".."] } },
  test: { environment: "jsdom", include: ["tests/*.test.{ts,tsx}"], setupFiles: ["tests/setup.ts"], restoreMocks: true },
});

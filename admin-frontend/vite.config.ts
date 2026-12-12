// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/vite.config.ts)
//   Purpose   : Vite build config (React + Tailwind v4) and dev proxy to NGINX.
//   Data flow : DF-0 (build)
//   Input     : -
//   Output    : dist/
//   Used by   : npm run build
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  base: "/",
  build: { outDir: "dist", sourcemap: false, chunkSizeWarningLimit: 900 },
  server: { proxy: { "/api": "http://localhost:8080", "/health": "http://localhost:8080" } },
});

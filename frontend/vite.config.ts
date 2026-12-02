import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const backend = "http://127.0.0.1:8080";

// The production build is written into the Python package so the backend serves it.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "../backend/mh_alert/static",
    emptyOutDir: true,
  },
  server: {
    proxy: {
      "/api": backend,
      "/media": backend,
      "/ws": { target: backend, ws: true },
    },
  },
});

import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// В dev-режиме API проксируется на Gateway, поднятый через docker-compose.dev.yml (порт 18000).
const backend = process.env.VITE_BACKEND_URL ?? "http://localhost:18000";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/api": backend, "/health": backend, "/mcp": backend },
  },
});

import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const backend = process.env.PM_BACKEND ?? "http://localhost:8765";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target: backend, changeOrigin: true },
      "/auth": { target: backend, changeOrigin: true },
    },
  },
});

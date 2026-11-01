import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The Python API (`python -m sandbox serve`). Override with SANDBOX_API=http://127.0.0.1:9000 npm run dev
const api = process.env.SANDBOX_API ?? "http://127.0.0.1:8765";

export default defineConfig({
  base: "/",
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/api": { target: api, changeOrigin: true } },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    rollupOptions: {
      output: { manualChunks: { react: ["react", "react-dom", "react-router-dom"], charts: ["recharts"] } },
    },
  },
  test: { environment: "node", include: ["src/**/*.test.ts"] },
});

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "");
  const port = Number(env.VITE_DEV_PORT) || 5173;
  const apiTarget = env.VITE_API_TARGET || "http://127.0.0.1:8000";
  const allowedHosts = (env.VITE_ALLOWED_HOSTS || "assessment.adthentic.ai,localhost,127.0.0.1")
    .split(",")
    .map((host) => host.trim())
    .filter(Boolean);

  return {
    plugins: [react(), tailwindcss()],
    server: {
      host: true,
      port,
      strictPort: true,
      allowedHosts,
      proxy: { "/api": apiTarget },
      watch: { ignored: ["**/*.zip", "**/*.sqlite"] },
    },
    preview: {
      host: true,
      port,
      allowedHosts,
    },
    test: { environment: "node", include: ["tests/**/*.test.jsx"] },
  };
});

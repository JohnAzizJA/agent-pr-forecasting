import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The backend started as app/backend/README.md says. Its endpoints live under /api, and Vite forwards
// those calls unchanged, so the browser only ever talks to the frontend.
const BACKEND_URL = "http://localhost:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": BACKEND_URL,
    },
  },
});

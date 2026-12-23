import react from "@vitejs/plugin-react";
import tailwind from "@tailwindcss/vite";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react(), tailwind()],
  build: { outDir: "../src/tax_engine/web/dist", emptyOutDir: true },
  test: { environment: "jsdom" },
});

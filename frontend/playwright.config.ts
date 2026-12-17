import { defineConfig, devices } from "@playwright/test";

const port = process.env.E2E_PORT ?? "3109";

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  // The first load of a cold backend and browser can exceed the 5 s default on slower machines.
  expect: { timeout: 20_000 },
  retries: 0,
  reporter: [["list"]],
  outputDir: "../var/playwright",
  use: {
    baseURL: process.env.E2E_BASE_URL ?? `http://127.0.0.1:${port}`,
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } }],
  // A production build on its own port: no on-demand compilation or dependency reloads during a test,
  // and never a stale dev server or the Docker frontend that may already hold 3101.
  webServer: process.env.E2E_BASE_URL
    ? undefined
    : {
        command: `pnpm build && pnpm exec vite preview --host 127.0.0.1 --port ${port} --strictPort`,
        url: `http://127.0.0.1:${port}`,
        reuseExistingServer: false,
        timeout: 180_000,
      },
});

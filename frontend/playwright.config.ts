import { randomUUID } from 'node:crypto'
import { defineConfig, devices } from '@playwright/test'

// Dedicated E2E ports: never reuse the real local dev services on 8000/5173,
// which may be connected to the real Qwen Runtime.
const MAIN_BACKEND_PORT = Number(process.env.E2E_MAIN_BACKEND_PORT ?? 8100)
const RUNTIME_BACKEND_PORT = Number(process.env.E2E_RUNTIME_BACKEND_PORT ?? 8101)
const MAIN_WEB_PORT = Number(process.env.E2E_MAIN_WEB_PORT ?? 5273)
const RUNTIME_WEB_PORT = Number(process.env.E2E_RUNTIME_WEB_PORT ?? 5274)
const MAIN_API = `http://127.0.0.1:${MAIN_BACKEND_PORT}`
const RUNTIME_API = `http://127.0.0.1:${RUNTIME_BACKEND_PORT}`
const E2E_RUN_ID =
  process.env.E2E_RUN_ID ?? `run-${Date.now()}-${randomUUID().replaceAll('-', '').slice(0, 12)}`
process.env.E2E_RUN_ID = E2E_RUN_ID

export default defineConfig({
  testDir: './tests/e2e',
  testMatch: /.*\.spec\.ts/,
  globalTeardown: './tests/e2e/global-teardown.ts',
  fullyParallel: false,
  workers: 1,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: [['list']],
  use: {
    baseURL: `http://127.0.0.1:${MAIN_WEB_PORT}`,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'off',
  },
  projects: [
    {
      name: 'chromium',
      testIgnore: /runtime.*\.spec\.ts/,
      use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 1000 } },
    },
    {
      // Real FastAPI + PostgreSQL + Runtime + FakeProvider; only the external
      // model transport is replaced. The Vite instance proxies to the runtime port.
      name: 'runtime',
      testMatch: /runtime.*\.spec\.ts/,
      use: {
        ...devices['Desktop Chrome'],
        viewport: { width: 1440, height: 1000 },
        baseURL: `http://127.0.0.1:${RUNTIME_WEB_PORT}`,
      },
    },
  ],
  webServer: [
    {
      command: '..\\backend\\.venv\\Scripts\\python.exe tests/e2e/run_backend.py',
      url: `${MAIN_API}/health/live`,
      timeout: 180_000,
      reuseExistingServer: false,
      env: {
        E2E_RUN_ID,
        E2E_MAIN_BACKEND_PORT: String(MAIN_BACKEND_PORT),
        E2E_MAIN_WEB_PORT: String(MAIN_WEB_PORT),
      },
    },
    {
      command: '..\\backend\\.venv\\Scripts\\python.exe tests/e2e/runtime_app.py',
      url: `${RUNTIME_API}/health/live`,
      timeout: 240_000,
      reuseExistingServer: false,
      env: {
        E2E_RUN_ID,
        E2E_RUNTIME_BACKEND_PORT: String(RUNTIME_BACKEND_PORT),
        E2E_RUNTIME_WEB_PORT: String(RUNTIME_WEB_PORT),
      },
    },
    {
      command: `npm run dev -- --host 127.0.0.1 --port ${MAIN_WEB_PORT}`,
      url: `http://127.0.0.1:${MAIN_WEB_PORT}`,
      timeout: 120_000,
      reuseExistingServer: false,
      env: { VITE_API_PROXY_TARGET: MAIN_API },
    },
    {
      command: `npm run dev -- --host 127.0.0.1 --port ${RUNTIME_WEB_PORT}`,
      url: `http://127.0.0.1:${RUNTIME_WEB_PORT}`,
      timeout: 120_000,
      reuseExistingServer: false,
      env: { VITE_API_PROXY_TARGET: RUNTIME_API },
    },
  ],
})

import process from 'node:process'
import { defineConfig, devices } from '@playwright/test'
import { ACCOUNT_POOL_SIZE } from './e2e/fixtures/accounts'

const isCI = !!process.env.CI

const workers = Number(process.env.E2E_WORKERS ?? 4)
if (!Number.isInteger(workers) || workers < 1 || workers > ACCOUNT_POOL_SIZE) {
  throw new Error(
    `E2E_WORKERS must be an integer between 1 and ${ACCOUNT_POOL_SIZE}, got "${process.env.E2E_WORKERS}"`
  )
}

export default defineConfig({
  testDir: './e2e',
  fullyParallel: true,
  forbidOnly: isCI,
  retries: isCI ? 2 : 0,
  workers,
  reporter: isCI
    ? [['list'], ['junit', { outputFile: 'test-results/junit.xml' }], ['html', { open: 'never' }]]
    : [['list'], ['html', { open: 'never' }]],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? 'https://localhost',
    ignoreHTTPSErrors: true,
    locale: 'en-US',
    trace: 'on-first-retry',
    screenshot: 'only-on-failure'
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] }
    }
  ]
})

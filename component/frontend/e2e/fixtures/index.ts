import { test as base, expect } from '@playwright/test'
import { accountFor, type Account } from './accounts'

interface WorkerFixtures {
  account: Account
}

export const test = base.extend<object, WorkerFixtures>({
  account: [
    // eslint-disable-next-line no-empty-pattern -- Playwright requires a destructured first argument
    async ({}, use, workerInfo) => {
      await use(accountFor(workerInfo.parallelIndex))
    },
    { scope: 'worker' }
  ],
  // With FRONTEND_MODE=all a fresh browser would land on the old frontend after login.
  storageState: async ({ baseURL }, use) => {
    if (!baseURL) {
      throw new Error('baseURL is not configured')
    }
    await use({
      cookies: [],
      origins: [
        {
          origin: new URL(baseURL).origin,
          localStorage: [{ name: 'preferredFrontend', value: 'vue3' }]
        }
      ]
    })
  }
})

export { expect }

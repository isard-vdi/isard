import { test as base, expect, type BrowserContext } from '@playwright/test'
import { accountFor, type Account, type Role } from './accounts'
import { ApiSession } from './api'
import { BookingWorld } from './bookings'

interface WorkerFixtures {
  account: Account
}

interface TestFixtures {
  /** Opens (and later closes) the API session of the worker's seeded account of a role. */
  sessionAs: (role: Role) => Promise<ApiSession>
  /** Seeds booking data through the API and removes it after the test. */
  world: BookingWorld
  /** Makes the browser context a logged-in one, with the cookies of an API session. */
  signIn: (session: ApiSession) => Promise<void>
}

export const test = base.extend<TestFixtures, WorkerFixtures>({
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
  },
  sessionAs: async ({ playwright, baseURL }, use, testInfo) => {
    const sessions = new Map<Role, ApiSession>()
    await use(async (role) => {
      if (!baseURL) throw new Error('baseURL is not configured')
      const existing = sessions.get(role)
      if (existing) return existing
      const session = await ApiSession.login(
        playwright,
        baseURL,
        accountFor(testInfo.parallelIndex, role)
      )
      sessions.set(role, session)
      return session
    })
    for (const session of sessions.values()) await session.dispose()
  },
  world: async ({ sessionAs }, use, testInfo) => {
    const admin = await sessionAs('admin')
    const tag = `${testInfo.parallelIndex}${Date.now().toString(36)}${testInfo.repeatEachIndex}`
    const world = new BookingWorld(tag, admin)
    await use(world)
    await world.dispose()
  },
  signIn: async ({ context }, use) => {
    await use(async (session) => {
      await (context as BrowserContext).addCookies(session.cookies)
    })
  }
})

export { expect }

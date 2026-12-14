// spec: specs/bookings.md
// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'
import { USE, openBooking } from './helpers'

test.use(USE)

test.describe('Desktop bookings: load error', () => {
  test('8. A desktop that does not exist shows the load error and its retry button, as an admin', async ({
    page,
    sessionAs,
    signIn
  }) => {
    // Only an admin is told the desktop is missing (404). Anyone else gets 403, which the app
    // turns into the access denied page.
    const user = await sessionAs('admin')
    const missing = 'e2e-desktop-that-does-not-exist'

    await signIn(user)
    await openBooking(page, 'desktop', missing)

    const error = page.locator('[data-slot="booking-load-error"]')
    await expect(error).toBeVisible()
    const retry = error.getByRole('button', { name: 'Retry' })
    await expect(retry).toBeVisible()

    const again = page.waitForRequest(/\/api\/v4\/items?\/bookings?\/get-priority-desktop\//)
    await retry.click()
    await again
    await expect(error).toBeVisible()
  })
})

test.describe('Desktop bookings: access denied', () => {
  test('9a. A user who cannot see the desktop is sent to the access denied page', async ({
    page,
    sessionAs,
    signIn
  }) => {
    const user = await sessionAs('user')

    await signIn(user)
    await openBooking(page, 'desktop', 'e2e-desktop-that-does-not-exist')

    await expect(page).toHaveURL(/\/error\/403$/)
    await expect(page.getByRole('heading', { name: 'Access Denied' })).toBeVisible()
  })
})

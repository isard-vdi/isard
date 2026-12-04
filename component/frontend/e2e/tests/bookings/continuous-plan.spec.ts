// spec: specs/bookings.md
// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'
import { anchor, at, range } from '../../fixtures/time'
import {
  USE,
  windowCards,
  backgroundCards,
  bookingCards,
  cardText,
  openBooking,
  noPlanCards
} from './helpers'

test.use(USE)

test.describe('Desktop bookings: continuous plan', () => {
  test('1. Desktop with a continuous plan and bookings shows them, the availability and the status bar', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [
        { priority: 500, forbidTime: 15, maxTime: 120, maxItems: 4, userIds: [owner.userId] }
      ],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 8), at(base, 1, 20))
    const desktop = await world.desktop(owner, 'continuous', gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 10), at(base, 0, 12), 'Lab one')
    await world.booking(owner, 'desktop', desktop, at(base, 1, 14), at(base, 1, 16), 'Lab two')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)

    await expect(page.getByRole('heading', { name: `e2e ${world.tag} continuous` })).toBeVisible()
    await expect(bookingCards(page)).toHaveCount(2)
    await expect
      .poll(() => cardText(bookingCards(page).first()))
      .toBe(`e2e ${world.tag} Lab one ${range(at(base, 0, 10), at(base, 0, 12))}`)
    await expect(windowCards(page, 'Available').first()).toBeVisible()
    await expect(noPlanCards(page).first()).toBeVisible()
    await expect(page.locator('[data-slot="booking-nothing-bookable"]')).toHaveCount(0)

    const limits = page.locator('[data-slot="booking-status-limits"]')
    await expect(limits).toContainText('15 min')
    await expect(limits).toContainText('120 min')
    await expect(limits).toContainText(/Maximum bookings:\s*4/)
    await expect(page.locator('[data-slot="booking-status-next"]')).toBeVisible()
  })
})

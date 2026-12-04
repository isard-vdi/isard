// spec: specs/bookings.md
// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'
import { anchor, at, windowRange } from '../../fixtures/time'
import { USE, windowCards, backgroundCards, bookingCards, openBooking } from './helpers'

test.use(USE)

test.describe('Desktop bookings: fragmented plan', () => {
  test('2. Fragmented plan with the strict rule (limits 0, 30 and 1) shows every window and the limits', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [{ priority: 500, forbidTime: 0, maxTime: 30, maxItems: 1, userIds: [owner.userId] }],
      allowed: { roles: false, users: [owner.userId] }
    })
    const plans = [
      [at(base, 0, 8), at(base, 0, 12)],
      [at(base, 0, 14), at(base, 0, 18)],
      [at(base, 1, 8), at(base, 1, 12)]
    ] as const
    for (const [start, end] of plans) await world.plan(gpu, start, end)
    const desktop = await world.desktop(owner, 'fragmented', gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 8), at(base, 0, 8.5), 'Only one')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)

    await expect(bookingCards(page)).toHaveCount(1)
    // Two days share the same 08:00 - 11:59 window text, so it is counted twice.
    await expect(windowCards(page, 'Available')).toHaveCount(3)
    await expect(
      windowCards(page, 'Available', windowRange(at(base, 0, 8), at(base, 0, 12)))
    ).toHaveCount(2)
    await expect(
      windowCards(page, 'Available', windowRange(at(base, 0, 14), at(base, 0, 18)))
    ).toHaveCount(1)
    const limits = page.locator('[data-slot="booking-status-limits"]')
    await expect(limits).toContainText(/Advance time needed:\s*0 min/)
    await expect(limits).toContainText(/Maximum booking time:\s*30 min/)
    await expect(limits).toContainText(/Maximum bookings:\s*1/)
  })
})

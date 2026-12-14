// spec: specs/bookings.md
// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'
import { anchor, at } from '../../fixtures/time'
import { USE, windowCards, fullCards, openBooking } from './helpers'

test.use(USE)

test.describe('Desktop bookings: capacity', () => {
  test('6. Two GPUs with the capacity of one used up leave the window unavailable', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const filler = await sessionAs('manager')
    const base = anchor()
    const users = [owner.userId, filler.userId]
    const rules = (viewer: number, other: number) => [
      { priority: viewer, forbidTime: 0, maxTime: 600, maxItems: 4, userIds: [owner.userId] },
      { priority: other, forbidTime: 0, maxTime: 600, maxItems: 4, userIds: [filler.userId] }
    ]
    const wide = await world.gpuProfile({
      rules: rules(500, 600),
      allowed: { roles: false, users }
    })
    // One unit only: the filler's booking takes all of it, and it outranks the viewer.
    const small = await world.gpuProfile({
      model: 'NVIDIA-A10',
      profile: '24Q',
      rules: rules(500, 600),
      allowed: { roles: false, users }
    })
    for (const gpu of [wide, small]) await world.plan(gpu, at(base, 0, 8), at(base, 0, 17))
    const fillerDesktop = await world.desktop(filler, 'filler', small)
    await world.booking(
      filler,
      'desktop',
      fillerDesktop,
      at(base, 0, 8),
      new Date(at(base, 0, 17).getTime() - 60_000),
      'Full'
    )
    const desktop = await world.desktop(owner, 'two gpus', [wide, small])

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)

    await expect(page.locator('[data-slot="booking-nothing-bookable"]')).toHaveText(
      'Everything is booked on these dates.'
    )
    await expect(fullCards(page).first()).toBeVisible()
    await expect(windowCards(page, 'Available')).toHaveCount(0)
  })
})

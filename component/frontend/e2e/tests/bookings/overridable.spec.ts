// spec: specs/bookings.md
// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'
import { anchor, at, range } from '../../fixtures/time'
import { USE, windowCards, backgroundCards, bookingCards, openBooking } from './helpers'
import type { Role } from '../../fixtures/accounts'
import type { ApiSession } from '../../fixtures/api'
import type { BookingWorld } from '../../fixtures/bookings'

test.use(USE)

// A10 24Q is one unit: a single booking fills the window, so what it leaves depends on rank.
const profile = { model: 'NVIDIA-A10', profile: '24Q' }

test.describe('Desktop bookings: overridable windows', () => {
  async function scene(
    { world, sessionAs }: { world: BookingWorld; sessionAs: (role: Role) => Promise<ApiSession> },
    viewerRole: Role,
    viewerPriority: number,
    holderRole: Role,
    holderPriority: number
  ) {
    const viewer = await sessionAs(viewerRole)
    const holder = await sessionAs(holderRole)
    const base = anchor()
    const gpu = await world.gpuProfile({
      ...profile,
      rules: [
        {
          priority: viewerPriority,
          forbidTime: 0,
          maxTime: 600,
          maxItems: 4,
          userIds: [viewer.userId]
        },
        {
          priority: holderPriority,
          forbidTime: 0,
          maxTime: 600,
          maxItems: 4,
          userIds: [holder.userId]
        }
      ],
      allowed: { roles: false, users: [viewer.userId, holder.userId] }
    })
    await world.plan(gpu, at(base, 0, 8), at(base, 0, 18))
    const held = at(base, 0, 10)
    const heldEnd = at(base, 0, 12)
    const holderDesktop = await world.desktop(holder, 'holder', gpu)
    await world.booking(holder, 'desktop', holderDesktop, held, heldEnd, 'Held')
    const viewerDesktop = await world.desktop(viewer, 'viewer', gpu)
    return { viewer, base, held, heldEnd, viewerDesktop }
  }

  test('10. A booking of lower priority shows as overridable to the user who outranks it', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const s = await scene({ world, sessionAs }, 'advanced', 800, 'user', 300)
    await signIn(s.viewer)
    await openBooking(page, 'desktop', s.viewerDesktop, s.base)

    await expect(windowCards(page, 'Overridable', range(s.held, s.heldEnd))).toHaveCount(1)
    await expect(windowCards(page, 'Available').first()).toBeVisible()
    // The other user's booking is not the viewer's own: it is a window, not a booking card.
    await expect(bookingCards(page)).toHaveCount(0)
    await expect(page.locator('[data-slot="booking-nothing-bookable"]')).toHaveCount(0)
  })

  test('11. A booking of higher priority leaves the window unavailable, not overridable', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const s = await scene({ world, sessionAs }, 'user', 300, 'advanced', 800)
    await signIn(s.viewer)
    await openBooking(page, 'desktop', s.viewerDesktop, s.base)

    await expect(windowCards(page, 'Available').first()).toBeVisible()
    await expect(windowCards(page, 'Overridable')).toHaveCount(0)
  })

  test('12. A booking of the same priority is not overridable either', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const s = await scene({ world, sessionAs }, 'advanced', 500, 'manager', 500)
    await signIn(s.viewer)
    await openBooking(page, 'desktop', s.viewerDesktop, s.base)

    await expect(windowCards(page, 'Available').first()).toBeVisible()
    await expect(windowCards(page, 'Overridable')).toHaveCount(0)
  })

  test('13. A plan window held only by overridable bookings still counts as bookable', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const s = await scene({ world, sessionAs }, 'advanced', 800, 'user', 300)
    await signIn(s.viewer)
    await openBooking(page, 'desktop', s.viewerDesktop, s.base)

    await expect(windowCards(page, 'Overridable').first()).toBeVisible()
    await expect(page.locator('[data-slot="booking-nothing-bookable"]')).toHaveCount(0)
  })

  test('14. The availability layer hides and shows the overridable windows', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const s = await scene({ world, sessionAs }, 'advanced', 800, 'user', 300)
    await signIn(s.viewer)
    await openBooking(page, 'desktop', s.viewerDesktop, s.base)
    const overridable = windowCards(page, 'Overridable')
    await expect(overridable).toHaveCount(1)

    await page.getByRole('button', { name: 'Availability' }).click()
    await expect(overridable).toHaveCount(0)
    await page.getByRole('button', { name: 'Availability' }).click()
    await expect(overridable).toHaveCount(1)
  })

  test('15. The status bar shows the limits of the rule that makes the viewer outrank', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const s = await scene({ world, sessionAs }, 'advanced', 800, 'user', 300)
    await signIn(s.viewer)
    await openBooking(page, 'desktop', s.viewerDesktop, s.base)

    const limits = page.locator('[data-slot="booking-status-limits"]')
    await expect(limits).toContainText(/Maximum booking time:\s*600 min/)
    await expect(limits).toContainText(/Maximum bookings:\s*4/)
  })
})

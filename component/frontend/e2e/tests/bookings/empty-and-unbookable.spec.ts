// spec: specs/bookings.md
// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'
import { anchor, at } from '../../fixtures/time'
import { USE, openBooking, noPlanCards } from './helpers'

test.use(USE)

const rule = (userId: string) => ({
  priority: 500,
  forbidTime: 0,
  maxTime: 120,
  maxItems: 4,
  userIds: [userId]
})

test.describe('Desktop bookings: nothing to book', () => {
  test('3. GPU without any plan says that nothing can be booked', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: false, users: [owner.userId] }
    })
    const desktop = await world.desktop(owner, 'no plan', gpu)

    await signIn(owner)
    await openBooking(page, 'desktop', desktop)

    await expect(page.locator('[data-slot="booking-nothing-bookable"]')).toHaveText(
      'Nothing can be booked on these dates.'
    )
    await expect(noPlanCards(page).first()).toBeVisible()
  })

  test('4. Desktop without a GPU profile shows the no-GPU-profile state', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const desktop = await world.desktop(owner, 'no gpu')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop)

    const state = page.locator('[data-slot="booking-no-gpu-profile"]')
    await expect(state).toContainText('Nothing to book')
    await expect(state).toContainText("This desktop has no GPU profile, so it can't be booked.")
    await expect(page.locator('[data-slot="booking-nothing-bookable"]')).toHaveCount(0)
  })

  test('5. Profile that the role is not allowed to use shows the no-GPU-profile state', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('user')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: ['user'], users: false }
    })
    await world.plan(gpu, at(base, 0, 8), at(base, 0, 12))
    const desktop = await world.desktop(owner, 'revoked', gpu)
    // The desktop keeps the profile, but the role loses the right to it.
    await world.admin.request('POST', '/item/allowed/update/reservables_vgpus', {
      id: gpu.vgpuId,
      allowed: { roles: ['admin'], categories: false, groups: false, users: false }
    })

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)

    await expect(page.locator('[data-slot="booking-no-gpu-profile"]')).toContainText(
      "This desktop has no GPU profile, so it can't be booked."
    )
  })
})

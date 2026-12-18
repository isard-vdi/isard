// spec: specs/bookings.md
// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'
import { anchor, at, range } from '../../fixtures/time'
import { USE, bookingCards, cardText, openBooking } from './helpers'

test.use(USE)

test.describe('Deployment bookings', () => {
  test('7. Deployment with bookings shows them, and a user is denied access', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const member = await sessionAs('manager')
    const student = await sessionAs('user')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [{ priority: 500, forbidTime: 0, maxTime: 240, maxItems: 4, userIds: [owner.userId] }],
      // A deployment checks the hardware by role, for each user that is given the deployment.
      allowed: { roles: ['advanced', 'manager'], users: false }
    })
    await world.plan(gpu, at(base, 0, 8), at(base, 0, 18))
    const deployment = await world.deployment(owner, 'class', [member.userId], gpu)
    await world.booking(owner, 'deployment', deployment, at(base, 0, 9), at(base, 0, 11), 'Class')

    await signIn(owner)
    await openBooking(page, 'deployment', deployment, base)

    await expect(bookingCards(page)).toHaveCount(1)
    await expect
      .poll(() => cardText(bookingCards(page).first()))
      .toBe(`e2e ${world.tag} Class ${range(at(base, 0, 9), at(base, 0, 11))}`)

    // The owner's page would renew the student's token and, cut off by the goto, log it out.
    await page.goto('about:blank')
    // The student has one session: the browser takes it over from the API.
    await page.context().clearCookies()
    await signIn(student)
    await page.clock.install({ time: base })
    await page.goto(`/frontend/bookings/deployment/${deployment}`)

    await expect(page).toHaveURL(/\/error\/403$/)
    await expect(page.getByText('Access Denied')).toBeVisible()
    await expect(bookingCards(page)).toHaveCount(0)
  })
})

// spec: specs/bookings.md
// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'
import { anchor, at } from '../../fixtures/time'
import { USE, windowCards, backgroundCards, bookingCards, openBooking } from './helpers'

test.use(USE)

test.describe('Desktop bookings: layers and views', () => {
  test('9. The availability and bookings layers toggle, and the month view marks the bookable days', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [{ priority: 500, forbidTime: 0, maxTime: 240, maxItems: 4, userIds: [owner.userId] }],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 8), at(base, 0, 18))
    const desktop = await world.desktop(owner, 'layers', gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 10), at(base, 0, 12), 'Layered')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)

    const availability = page.getByRole('button', { name: 'Availability' })
    const bookings = page.getByRole('button', { name: 'Bookings' })
    await expect(availability).toHaveAttribute('aria-pressed', 'true')
    await expect(bookings).toHaveAttribute('aria-pressed', 'true')
    await expect(bookingCards(page)).toHaveCount(1)
    await expect(backgroundCards(page).first()).toBeVisible()

    await availability.click()
    await expect(availability).toHaveAttribute('aria-pressed', 'false')
    await expect(backgroundCards(page)).toHaveCount(0)
    await expect(bookingCards(page)).toHaveCount(1)

    await availability.click()
    await bookings.click()
    await expect(bookings).toHaveAttribute('aria-pressed', 'false')
    await expect(bookingCards(page)).toHaveCount(0)
    await expect(backgroundCards(page).first()).toBeVisible()
    await bookings.click()

    const monthRequest = page.waitForRequest((request) => /get-desktop/.test(request.url()))
    await page.getByRole('button', { name: 'Month' }).click()
    await monthRequest
    await expect(bookingCards(page).first()).toBeVisible()
    await expect(backgroundCards(page)).toHaveCount(0)
    const dayNumber = (label: string) =>
      page.locator('[data-slot="scheduler-month-day-number"]').filter({ hasText: label })
    await expect(dayNumber('Available')).toHaveCount(1)
    await expect(page.locator('[data-slot="scheduler-month-day-number"]:enabled')).toHaveCount(1)
    await dayNumber('Available').click()
    await expect(page.getByRole('dialog')).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toBeHidden()

    // Back to the week: its availability comes from the cache, so there is no new request.
    await page.getByRole('button', { name: 'Week' }).click()
    await expect(backgroundCards(page).first()).toBeVisible()
  })
})

// spec: specs/booking-create.md
// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'
import { anchor, at, range } from '../../fixtures/time'
import { windowCards } from '../bookings/helpers'
import {
  USE,
  bookingCards,
  dayOf,
  dragOver,
  openAddBooking,
  openBooking,
  submit,
  timeOf
} from './helpers'

test.use(USE)

// The browser clock is the anchor (Wednesday 06:00 UTC), so the form starts at 06:15 and ends an hour later.
const START = (base: Date) => at(base, 0, 6.25)
const END = (base: Date) => at(base, 0, 7.25)

test.describe('Create a booking', () => {
  test('1. The add booking button opens the form with the next quarter hour and an hour', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [{ priority: 500, forbidTime: 0, maxTime: 120, maxItems: 4, userIds: [owner.userId] }],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'defaults', gpu)

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const dialog = await openAddBooking(page)

    await expect(dialog.getByLabel('Start date')).toHaveValue(dayOf(START(base)))
    await expect(dialog.getByLabel('Start time')).toHaveValue(timeOf(START(base)))
    await expect(dialog.getByLabel('End date')).toHaveValue(dayOf(END(base)))
    await expect(dialog.getByLabel('End time')).toHaveValue(timeOf(END(base)))
  })

  test('2. A booking inside a plan window is created and drawn in the calendar', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [{ priority: 500, forbidTime: 0, maxTime: 120, maxItems: 4, userIds: [owner.userId] }],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'create', gpu)

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    await expect(bookingCards(page)).toHaveCount(0)
    const dialog = await openAddBooking(page)
    await dialog.getByLabel('Title').fill('Morning lab')
    await submit(dialog)

    await expect(page.getByText('Booking created')).toBeVisible()
    await expect(dialog).toBeHidden()
    const card = bookingCards(page).filter({ hasText: 'Morning lab' })
    await expect(card).toHaveCount(1)
    await expect(card).toContainText(range(START(base), END(base)))
  })

  test('3. The times of the form can be changed before the booking is created', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [{ priority: 500, forbidTime: 0, maxTime: 120, maxItems: 4, userIds: [owner.userId] }],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'times', gpu)

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const dialog = await openAddBooking(page)
    await dialog.getByLabel('Title').fill('Afternoon lab')
    await dialog.getByLabel('Start time').fill('14:00')
    await dialog.getByLabel('End time').fill('15:30')
    await submit(dialog)

    const card = bookingCards(page).filter({ hasText: 'Afternoon lab' })
    await expect(card).toHaveCount(1)
    await expect(card).toContainText(range(at(base, 0, 14), at(base, 0, 15.5)))
  })

  test('4. Cancel closes the form without creating a booking', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [{ priority: 500, forbidTime: 0, maxTime: 120, maxItems: 4, userIds: [owner.userId] }],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'cancel', gpu)

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const dialog = await openAddBooking(page)
    await dialog.getByLabel('Title').fill('Never created')
    await dialog.getByRole('button', { name: 'Cancel' }).click()

    await expect(dialog).toBeHidden()
    await expect(bookingCards(page)).toHaveCount(0)
  })

  test('5. A deployment owner books a deployment', async ({ page, world, sessionAs, signIn }) => {
    const owner = await sessionAs('advanced')
    const member = await sessionAs('manager')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [{ priority: 500, forbidTime: 0, maxTime: 120, maxItems: 4, userIds: [owner.userId] }],
      allowed: { roles: ['advanced', 'manager'], users: false }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const deployment = await world.deployment(owner, 'class', [member.userId], gpu)

    await signIn(owner)
    await openBooking(page, 'deployment', deployment, base)
    const dialog = await openAddBooking(page)
    await dialog.getByLabel('Title').fill('Class')
    await submit(dialog)

    await expect(page.getByText('Booking created')).toBeVisible()
    await expect(bookingCards(page).filter({ hasText: 'Class' })).toHaveCount(1)
  })

  // The server refuses a start up to the rule's advance time from now (the minute the clock is
  // pinned to is 06:00, so 06:30 is refused and the next quarter hour is 06:45).
  test("13. The form starts after the advance time of the user's rule", async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [
        { priority: 500, forbidTime: 30, maxTime: 120, maxItems: 4, userIds: [owner.userId] }
      ],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'advance', gpu)

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const dialog = await openAddBooking(page)

    await expect(dialog.getByLabel('Start date')).toHaveValue(dayOf(at(base, 0, 6.75)))
    await expect(dialog.getByLabel('Start time')).toHaveValue(timeOf(at(base, 0, 6.75)))
    await expect(dialog.getByLabel('End time')).toHaveValue(timeOf(at(base, 0, 7.75)))
    await dialog.getByLabel('Title').fill('Advance lab')
    await submit(dialog)

    await expect(dialog).toBeHidden()
    const card = bookingCards(page).filter({ hasText: 'Advance lab' })
    await expect(card).toHaveCount(1)
    await expect(card).toContainText(range(at(base, 0, 6.75), at(base, 0, 7.75)))
  })

  test('15. A drag that starts inside the advance time opens the form moved, and says why', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [
        { priority: 500, forbidTime: 30, maxTime: 120, maxItems: 4, userIds: [owner.userId] }
      ],
      allowed: { roles: false, users: [owner.userId] }
    })
    const planStart = at(base, 0, 6)
    const planEnd = at(base, 0, 20)
    await world.plan(gpu, planStart, planEnd)
    const desktop = await world.desktop(owner, 'dragadvance', gpu)

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    // The planner ends the window one minute before the plan's end.
    const window = windowCards(page, 'Available')
    await dragOver(
      page,
      window,
      { start: planStart, end: new Date(planEnd.getTime() - 60_000) },
      { from: at(base, 0, 6.25), to: at(base, 0, 8) }
    )

    const dialog = page.getByRole('dialog', { name: 'Add booking' })
    await expect(dialog).toBeVisible()
    await expect(dialog.getByLabel('Start time')).toHaveValue(timeOf(at(base, 0, 6.75)))
    await expect(dialog.getByLabel('End time')).toHaveValue(timeOf(at(base, 0, 8)))
    await expect(
      dialog.getByText(
        "The start was moved to 06:45 because the booking requires 30 minutes' notice."
      )
    ).toBeVisible()
    await expect(page.locator('[data-slot="booking-overridable-warning"]')).toHaveCount(0)
  })

  test('16. A drag from one day into the next opens the form with both dates and books it', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [{ priority: 500, forbidTime: 0, maxTime: 600, maxItems: 4, userIds: [owner.userId] }],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 18), at(base, 1, 6))
    const desktop = await world.desktop(owner, 'overnight', gpu)
    // The drag runs from 22:00 down to 02:00 in the next column: the whole day has to be on screen.
    await page.setViewportSize({ width: 1280, height: 1400 })

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    // The window is drawn in both days: the first part runs from 18:00 to midnight.
    await dragOver(
      page,
      windowCards(page, 'Available').first(),
      { start: at(base, 0, 18), end: at(base, 1, 0) },
      { from: at(base, 0, 22), to: at(base, 1, 2) },
      { days: 1 }
    )

    const dialog = page.getByRole('dialog', { name: 'Add booking' })
    await expect(dialog).toBeVisible()
    await expect(dialog.getByLabel('Start date')).toHaveValue(dayOf(at(base, 0, 22)))
    await expect(dialog.getByLabel('Start time')).toHaveValue(timeOf(at(base, 0, 22)))
    await expect(dialog.getByLabel('End date')).toHaveValue(dayOf(at(base, 1, 2)))
    await expect(dialog.getByLabel('End time')).toHaveValue(timeOf(at(base, 1, 2)))

    await submit(dialog)
    await expect(dialog).toHaveCount(0)
    // One booking, drawn in both days.
    await expect(bookingCards(page)).toHaveCount(2)
  })
})

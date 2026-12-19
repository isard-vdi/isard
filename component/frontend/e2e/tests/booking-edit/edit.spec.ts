// spec: specs/booking-edit.md
// seed: tests/seed.spec.ts

import type { Role } from '../../fixtures/accounts'
import type { ApiSession } from '../../fixtures/api'
import type { BookingWorld } from '../../fixtures/bookings'
import { test, expect } from '../../fixtures'
import { anchor, at, range } from '../../fixtures/time'
import {
  USE,
  bookingCards,
  bookingChanges,
  bookingModal,
  cardText,
  changeStep,
  confirmDate,
  dragCard,
  nextChange,
  openBooking,
  sent,
  timeOf
} from './helpers'

test.use(USE)

const rule = (userId: string, maxTime = 120) => ({
  priority: 500,
  forbidTime: 0,
  maxTime,
  maxItems: 4,
  userIds: [userId]
})

/** A desktop of the advanced user with a GPU profile planned on the anchor's Wednesday. */
async function desktopWithPlan(
  world: BookingWorld,
  sessionAs: (role: Role) => Promise<ApiSession>,
  name: string,
  { maxTime = 120, planDays = 1 } = {}
) {
  const owner = await sessionAs('advanced')
  const base = anchor()
  const gpu = await world.gpuProfile({
    rules: [rule(owner.userId, maxTime)],
    allowed: { roles: false, users: [owner.userId] }
  })
  await world.plan(gpu, at(base, 0, 6), at(base, planDays - 1, 20))
  const desktop = await world.desktop(owner, name, gpu)
  return { owner, base, desktop }
}

/**
 * The scene of the overridable windows suite: one A10 24Q unit planned from 08:00 to 18:00, another
 * user's booking from 10:00 to 12:00, and the viewer's own booking from 08:00 to 09:00.
 */
async function rankedScene(
  world: BookingWorld,
  sessionAs: (role: Role) => Promise<ApiSession>,
  viewer: { role: Role; priority: number },
  holder: { role: Role; priority: number }
) {
  const owner = await sessionAs(viewer.role)
  const other = await sessionAs(holder.role)
  const base = anchor()
  const ranked = (userId: string, priority: number) => ({
    priority,
    forbidTime: 0,
    maxTime: 600,
    maxItems: 4,
    userIds: [userId]
  })
  const gpu = await world.gpuProfile({
    model: 'NVIDIA-A10',
    profile: '24Q',
    rules: [ranked(owner.userId, viewer.priority), ranked(other.userId, holder.priority)],
    allowed: { roles: false, users: [owner.userId, other.userId] }
  })
  await world.plan(gpu, at(base, 0, 8), at(base, 0, 18))
  const holderDesktop = await world.desktop(other, 'holder', gpu)
  await world.booking(other, 'desktop', holderDesktop, at(base, 0, 10), at(base, 0, 12), 'Held')
  const desktop = await world.desktop(owner, 'viewer', gpu)
  const span = { start: at(base, 0, 8), end: at(base, 0, 9) }
  await world.booking(owner, 'desktop', desktop, span.start, span.end, 'Mine')
  return { owner, base, desktop, span }
}

test.describe('Change a booking', () => {
  test('1. Clicking an upcoming booking opens its fields editable, with Save and Delete', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const { owner, base, desktop } = await desktopWithPlan(world, sessionAs, 'fields')
    await world.booking(owner, 'desktop', desktop, at(base, 0, 8), at(base, 0, 9), 'Lab')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    await bookingCards(page).click()

    const dialog = bookingModal(page)
    await expect(dialog.getByLabel('Title')).toHaveValue(`e2e ${world.tag} Lab`)
    await expect(dialog.getByLabel('Start time')).toHaveValue(timeOf(at(base, 0, 8)))
    for (const label of ['Title', 'Start date', 'Start time', 'End date', 'End time']) {
      await expect(dialog.getByLabel(label)).toHaveJSProperty('readOnly', false)
    }
    await expect(dialog.getByRole('button', { name: 'Save' })).toBeVisible()
    await expect(dialog.getByRole('button', { name: 'Delete' })).toBeVisible()
  })

  test('2. Changing the dates in the modal asks first, then moves the booking', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const { owner, base, desktop } = await desktopWithPlan(world, sessionAs, 'modal')
    await world.booking(owner, 'desktop', desktop, at(base, 0, 8), at(base, 0, 9), 'Lab')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    await bookingCards(page).click()
    const dialog = bookingModal(page)
    await dialog.getByLabel('End time').fill(timeOf(at(base, 0, 10)))
    await dialog.getByRole('button', { name: 'Save' }).click()

    const ask = changeStep(page)
    await expect(ask).toContainText(
      `The booking will run from ${confirmDate(at(base, 0, 8))} to ${confirmDate(at(base, 0, 10))}.`
    )
    const change = nextChange(page)
    await ask.getByRole('button', { name: 'Change booking' }).click()

    expect(await change).toEqual(sent(at(base, 0, 8), at(base, 0, 10)))
    await expect(page.getByText('Booking updated')).toBeVisible()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect
      .poll(() => cardText(bookingCards(page)))
      .toBe(`e2e ${world.tag} Lab ${range(at(base, 0, 8), at(base, 0, 10))}`)
  })

  test('3. Dragging a card asks first: Back keeps the new dates, Escape puts it back', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const { owner, base, desktop } = await desktopWithPlan(world, sessionAs, 'drag')
    const span = { start: at(base, 0, 8), end: at(base, 0, 9) }
    await world.booking(owner, 'desktop', desktop, span.start, span.end, 'Lab')
    const moved = { start: at(base, 0, 9), end: at(base, 0, 10) }
    const title = `e2e ${world.tag} Lab`

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const requests = bookingChanges(page)
    const card = bookingCards(page)
    await dragCard(page, card, span, { minutes: 60 })

    const ask = changeStep(page)
    await expect(ask).toContainText(
      `The booking will run from ${confirmDate(moved.start)} to ${confirmDate(moved.end)}.`
    )
    await expect.poll(() => cardText(card)).toBe(`${title} ${range(moved.start, moved.end)}`)
    await ask.getByRole('button', { name: 'Back' }).click()
    const dialog = bookingModal(page)
    await expect(dialog.getByLabel('Start time')).toHaveValue(timeOf(moved.start))
    await expect(dialog.getByLabel('End time')).toHaveValue(timeOf(moved.end))
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect.poll(() => cardText(card)).toBe(`${title} ${range(span.start, span.end)}`)
    expect(requests).toHaveLength(0)

    await dragCard(page, card, span, { minutes: 60 })
    const change = nextChange(page)
    await ask.getByRole('button', { name: 'Change booking' }).click()

    expect(await change).toEqual(sent(moved.start, moved.end))
    await expect(page.getByText('Booking updated')).toBeVisible()
    await expect.poll(() => cardText(card)).toBe(`${title} ${range(moved.start, moved.end)}`)
  })

  test('4. Stretching either edge changes the end or the start', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const { owner, base, desktop } = await desktopWithPlan(world, sessionAs, 'stretch')
    await world.booking(owner, 'desktop', desktop, at(base, 0, 8), at(base, 0, 9), 'Lab')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const card = bookingCards(page)
    const ask = changeStep(page)

    await dragCard(
      page,
      card,
      { start: at(base, 0, 8), end: at(base, 0, 9) },
      {
        minutes: 30,
        edge: 'end'
      }
    )
    let change = nextChange(page)
    await ask.getByRole('button', { name: 'Change booking' }).click()
    expect(await change).toEqual(sent(at(base, 0, 8), at(base, 0, 9.5)))
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect
      .poll(() => cardText(card))
      .toBe(`e2e ${world.tag} Lab ${range(at(base, 0, 8), at(base, 0, 9.5))}`)

    await dragCard(
      page,
      card,
      { start: at(base, 0, 8), end: at(base, 0, 9.5) },
      {
        minutes: -30,
        edge: 'start'
      }
    )
    change = nextChange(page)
    await ask.getByRole('button', { name: 'Change booking' }).click()
    expect(await change).toEqual(sent(at(base, 0, 7.5), at(base, 0, 9.5)))
  })

  test('5. Dragging a card sideways moves the booking to the next day', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const { owner, base, desktop } = await desktopWithPlan(world, sessionAs, 'nextday', {
      planDays: 2
    })
    const span = { start: at(base, 0, 8), end: at(base, 0, 9) }
    await world.booking(owner, 'desktop', desktop, span.start, span.end, 'Lab')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    await dragCard(page, bookingCards(page), span, { days: 1 })

    const ask = changeStep(page)
    await expect(ask).toContainText(
      `The booking will run from ${confirmDate(at(base, 1, 8))} to ${confirmDate(at(base, 1, 9))}.`
    )
    const change = nextChange(page)
    await ask.getByRole('button', { name: 'Change booking' }).click()
    expect(await change).toEqual(sent(at(base, 1, 8), at(base, 1, 9)))
    await expect(page.getByText('Booking updated')).toBeVisible()
  })

  test('6. A drag onto another booking, or past the maximum time, is refused', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const { owner, base, desktop } = await desktopWithPlan(world, sessionAs, 'refused', {
      maxTime: 60
    })
    const first = { start: at(base, 0, 8), end: at(base, 0, 9) }
    await world.booking(owner, 'desktop', desktop, first.start, first.end, 'First')
    await world.booking(owner, 'desktop', desktop, at(base, 0, 10), at(base, 0, 11), 'Second')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const requests = bookingChanges(page)
    const card = bookingCards(page).filter({ hasText: 'First' })

    await dragCard(page, card, first, { minutes: 120 })
    await expect(page.getByText('There is already a booking at this time.')).toBeVisible()
    await expect(page.getByRole('dialog')).toHaveCount(0)

    await dragCard(page, card, first, { minutes: 60, edge: 'end' })
    await expect(page.getByText('A booking can last at most 60 minutes.')).toBeVisible()
    await expect(page.getByRole('dialog')).toHaveCount(0)

    await expect
      .poll(() => cardText(card))
      .toBe(`e2e ${world.tag} First ${range(first.start, first.end)}`)
    expect(requests).toHaveLength(0)
  })

  test('7. A move outside the plan window is refused by the server', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const { owner, base, desktop } = await desktopWithPlan(world, sessionAs, 'noplan')
    const span = { start: at(base, 0, 18), end: at(base, 0, 19) }
    await world.booking(owner, 'desktop', desktop, span.start, span.end, 'Late')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const card = bookingCards(page)
    await dragCard(page, card, span, { minutes: 120 })
    const ask = changeStep(page)
    await ask.getByRole('button', { name: 'Change booking' }).click()

    await expect(ask).toContainText('The booking does not fit in requested date')
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect
      .poll(() => cardText(card))
      .toBe(`e2e ${world.tag} Late ${range(span.start, span.end)}`)
  })

  test('8. A booking that has started has no handles, and opens read only', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const gpu = await world.gpuProfile({
      // A booking starting now may last up to the rule's advance time.
      rules: [{ ...rule(owner.userId), forbidTime: 60 }],
      allowed: { roles: false, users: [owner.userId] }
    })
    const now = new Date()
    await world.plan(
      gpu,
      new Date(now.getTime() - 3_600_000),
      new Date(now.getTime() + 4 * 3_600_000)
    )
    const desktop = await world.desktop(owner, 'started', gpu)
    await world.bookingNow(owner, desktop, 30, 'Running')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, now)
    const card = bookingCards(page)
    await expect(card).toHaveCount(1)
    await expect(card.locator('[data-edge]')).toHaveCount(0)
    await card.click()

    const dialog = bookingModal(page)
    await expect(dialog).toContainText('It can only be deleted.')
    await expect(dialog.getByLabel('Start time')).toHaveJSProperty('readOnly', true)
    await expect(dialog.getByRole('button', { name: 'Save' })).toHaveCount(0)
  })

  test('9. A drag into the advance time moves the booking to the first start allowed', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const { owner, base, desktop } = await desktopWithPlan(world, sessionAs, 'notice')
    const span = { start: at(base, 0, 6.5), end: at(base, 0, 7.5) }
    await world.booking(owner, 'desktop', desktop, span.start, span.end, 'Early')
    // The browser clock is 06:00 and a booking needs five minutes' notice: the first start offered is 06:15.
    const fitted = { start: at(base, 0, 6.25), end: at(base, 0, 7.25) }

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    await dragCard(page, bookingCards(page), span, { minutes: -30 })

    const ask = changeStep(page)
    await expect(ask).toContainText(
      `The booking will run from ${confirmDate(fitted.start)} to ${confirmDate(fitted.end)}.`
    )
    await expect(ask).toContainText(
      `The start was moved to ${timeOf(fitted.start)} because the booking requires 5 minutes' notice.`
    )
    const change = nextChange(page)
    await ask.getByRole('button', { name: 'Change booking' }).click()
    expect(await change).toEqual(sent(fitted.start, fitted.end))
    await expect(page.getByText('Booking updated')).toBeVisible()
  })

  test('10. Stretching the bottom edge into the next day ends the booking there', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const { owner, base, desktop } = await desktopWithPlan(world, sessionAs, 'overnight', {
      maxTime: 24 * 60,
      planDays: 2
    })
    const span = { start: at(base, 0, 18), end: at(base, 0, 19) }
    await world.booking(owner, 'desktop', desktop, span.start, span.end, 'Overnight')
    // The drag spans ten hours, more than the calendar shows at once on the default window.
    await page.setViewportSize({ width: 1280, height: 1000 })

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    await dragCard(page, bookingCards(page), span, { edge: 'end', days: 1, minutes: -600 })

    const ask = changeStep(page)
    await expect(ask).toContainText(
      `The booking will run from ${confirmDate(span.start)} to ${confirmDate(at(base, 1, 9))}.`
    )
    const change = nextChange(page)
    await ask.getByRole('button', { name: 'Change booking' }).click()
    expect(await change).toEqual(sent(span.start, at(base, 1, 9)))
    await expect(page.getByText('Booking updated')).toBeVisible()
    await expect(bookingCards(page).filter({ hasText: 'Overnight' })).toHaveCount(2)
  })

  test('11. A move partly over a booking of lower priority warns, and the server takes it', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const { owner, base, desktop, span } = await rankedScene(
      world,
      sessionAs,
      { role: 'advanced', priority: 800 },
      { role: 'user', priority: 300 }
    )
    const moved = { start: at(base, 0, 9.5), end: at(base, 0, 10.5) }

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    await dragCard(page, bookingCards(page), span, { minutes: 90 })

    const ask = changeStep(page)
    await expect(ask).toContainText(
      `The booking will run from ${confirmDate(moved.start)} to ${confirmDate(moved.end)}.`
    )
    await expect(ask).toContainText('This time includes bookings with a lower priority.')
    const change = nextChange(page)
    await ask.getByRole('button', { name: 'Change booking' }).click()
    expect(await change).toEqual(sent(moved.start, moved.end))
    await expect(page.getByText('Booking updated')).toBeVisible()
    await expect(page.getByRole('dialog')).toHaveCount(0)
  })

  test('12. A move onto a booking of the same priority is refused before sending', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const { owner, base, desktop, span } = await rankedScene(
      world,
      sessionAs,
      { role: 'advanced', priority: 500 },
      { role: 'manager', priority: 500 }
    )

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const requests = bookingChanges(page)
    await dragCard(page, bookingCards(page), span, { minutes: 90 })

    await expect(page.getByText('That time is fully booked.')).toBeVisible()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect
      .poll(() => cardText(bookingCards(page)))
      .toBe(`e2e ${world.tag} Mine ${range(span.start, span.end)}`)
    expect(requests).toHaveLength(0)
  })
})

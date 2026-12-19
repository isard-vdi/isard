import { expect, type Locator, type Page, type Request } from '@playwright/test'
import { dragArea } from '../bookings/helpers'

export { USE, bookingCards, cardText, openBooking } from '../bookings/helpers'
export { dayOf, timeOf } from '../booking-create/helpers'

const MINUTE = 60_000

/** How the change step prints a date: UTC, en-US (the tests pin both). */
export const confirmDate = (date: Date): string =>
  new Intl.DateTimeFormat('en-US', {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone: 'UTC'
  }).format(date)

export const bookingModal = (page: Page): Locator => page.getByRole('dialog', { name: 'Booking' })
export const changeStep = (page: Page): Locator =>
  page.getByRole('dialog', { name: 'Change this booking?' })

const isEdit = (request: Request) =>
  request.method() === 'PUT' &&
  /^\/api\/v4\/item\/booking\/event\/[^/]+\/edit$/.test(new URL(request.url()).pathname)

/** Collects the requests that change a booking, to show that a refused change sends none. */
export function bookingChanges(page: Page): Request[] {
  const sent: Request[] = []
  page.on('request', (request) => {
    if (isEdit(request)) sent.push(request)
  })
  return sent
}

/** Waits for the next change of a booking and gives the window it asks for. */
export async function nextChange(page: Page): Promise<{ start: string; end: string }> {
  const request = await page.waitForRequest(isEdit)
  const { start, end } = request.postDataJSON() as { start: string; end: string }
  return { start: new Date(start).toISOString(), end: new Date(end).toISOString() }
}

/** The window a change asks for, as `nextChange` gives it. */
export const sent = (start: Date, end: Date) => ({
  start: start.toISOString(),
  end: end.toISOString()
})

async function box(locator: Locator) {
  const shape = await locator.boundingBox()
  if (!shape) throw new Error('the element has no box')
  return shape
}

/**
 * Drags a booking card that spans `span`, or one of its edges, by `minutes` down and `days`
 * across. The vertical scale is read from the card, and a day is the width of a day column. The
 * calendar, or the page when the calendar does not scroll on its own, is scrolled until both ends
 * of the drag are inside the band `dragArea` gives, because the mouse cannot leave it.
 */
export async function dragCard(
  page: Page,
  card: Locator,
  span: { start: Date; end: Date },
  { minutes = 0, days = 0, edge }: { minutes?: number; days?: number; edge?: 'start' | 'end' }
): Promise<void> {
  await expect(card).toBeVisible()
  const grip = edge ? card.locator(`[data-edge="${edge}"]`) : card

  const measure = async () => {
    const shape = await box(card)
    const handle = await box(grip)
    const day = await box(page.locator('[data-slot="scheduler-week-day"]').first())
    const pixelsPerMinute = shape.height / ((span.end.getTime() - span.start.getTime()) / MINUTE)
    const from = { x: handle.x + handle.width / 2, y: handle.y + handle.height / 2 }
    const to = { x: from.x + days * day.width, y: from.y + minutes * pixelsPerMinute }
    return { from, to, top: shape.y }
  }
  const area = await dragArea(card)
  const inside = (y: number) => y >= area.top + 8 && y <= area.bottom - 8

  let now = await measure()
  for (let attempt = 0; attempt < 5 && !(inside(now.from.y) && inside(now.to.y)); attempt++) {
    const before = now.top
    await page.mouse.move(now.from.x, area.middle)
    await page.mouse.wheel(0, (now.from.y + now.to.y) / 2 - area.middle)
    await expect.poll(async () => (await measure()).top).not.toBe(before)
    now = await measure()
  }
  if (!(inside(now.from.y) && inside(now.to.y)))
    throw new Error('the drag does not fit the calendar')

  const { from, to } = now
  await page.mouse.move(from.x, from.y)
  await page.mouse.down()
  await page.mouse.move((from.x + to.x) / 2, (from.y + to.y) / 2, { steps: 4 })
  await page.mouse.move(to.x, to.y, { steps: 4 })
  await page.mouse.up()
}

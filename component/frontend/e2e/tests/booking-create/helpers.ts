import { expect, type Locator, type Page } from '@playwright/test'

import { dragArea } from '../bookings/helpers'

export { USE, openBooking, bookingCards } from '../bookings/helpers'

/** The date and time inputs read the local clock; the tests pin the browser to UTC. */
export const dayOf = (date: Date): string => date.toISOString().slice(0, 10)
export const timeOf = (date: Date): string => date.toISOString().slice(11, 16)

export async function openAddBooking(page: Page): Promise<Locator> {
  await page.getByRole('button', { name: 'Add booking' }).click()
  const dialog = page.getByRole('dialog', { name: 'Add booking' })
  await expect(dialog).toBeVisible()
  return dialog
}

export const submit = (dialog: Locator): Promise<void> =>
  dialog.getByRole('button', { name: 'Add booking' }).click()

/**
 * Drags over the calendar from one time to another. The vertical scale is read from `reference`,
 * a card that spans `span` in the lane the drag happens in. The calendar, or the page when the
 * calendar does not scroll on its own, is scrolled until both ends of the drag are inside the band
 * `dragArea` gives, because the mouse cannot leave it. With `days`, the drag ends that many day
 * columns across, at the time of day of `to`.
 */
export async function dragOver(
  page: Page,
  reference: Locator,
  span: { start: Date; end: Date },
  drag: { from: Date; to: Date },
  { days = 0 }: { days?: number } = {}
): Promise<void> {
  await expect(reference).toBeVisible()

  const measure = async () => {
    const box = await reference.boundingBox()
    if (!box) throw new Error('the reference card has no box')
    const pixelsPerMinute = box.height / ((span.end.getTime() - span.start.getTime()) / 60_000)
    const y = (date: Date) =>
      box.y + ((date.getTime() - span.start.getTime()) / 60_000) * pixelsPerMinute
    const day = days
      ? await page.locator('[data-slot="scheduler-week-day"]').first().boundingBox()
      : null
    const x = box.x + box.width / 2
    return {
      x,
      toX: x + days * (day?.width ?? 0),
      from: y(drag.from),
      to: y(new Date(drag.to.getTime() - days * 24 * 3_600_000)),
      top: box.y
    }
  }
  const area = await dragArea(reference)
  const inside = (y: number) => y >= area.top + 8 && y <= area.bottom - 8

  let now = await measure()
  for (let attempt = 0; attempt < 5 && !(inside(now.from) && inside(now.to)); attempt++) {
    const before = now.top
    await page.mouse.move(now.x, area.middle)
    await page.mouse.wheel(0, (now.from + now.to) / 2 - area.middle)
    await expect.poll(async () => (await measure()).top).not.toBe(before)
    now = await measure()
  }
  if (!(inside(now.from) && inside(now.to))) throw new Error('the drag does not fit the calendar')

  await page.mouse.move(now.x, now.from)
  await page.mouse.down()
  await page.mouse.move((now.x + now.toX) / 2, (now.from + now.to) / 2, { steps: 4 })
  await page.mouse.move(now.toX, now.to, { steps: 4 })
  await page.mouse.up()
}

import { expect, type Locator, type Page, type Request } from '@playwright/test'
import type { Allowed, BookingWorld, GpuProfile, PriorityRule } from '../../fixtures/bookings'

// Wide enough for twenty hours of the Hour scale, so a drag never leaves the screen. A missing
// control fails its action instead of timing out the test, which `test.fail()` would not accept.
export const USE = {
  timezoneId: 'UTC',
  locale: 'en-US',
  viewport: { width: 1600, height: 900 },
  actionTimeout: 10_000
} as const

export const MINUTE = 60_000
export const HOUR = 60 * MINUTE
const DAY = 24 * HOUR
const COLUMN = { Hour: 44, Day: 36 } as const
const LABEL_WIDTH = 208

export const later = (date: Date, ms: number): Date => new Date(date.getTime() + ms)

/** A card the planning page can show: no booking rules, no one allowed to book it. */
export const CARD: { rules: PriorityRule[]; allowed: Allowed } = {
  rules: [],
  allowed: { roles: false, users: false }
}

/** Pins the browser clock to `now`, then opens the planning page. */
export async function openPlanning(page: Page, now: Date): Promise<void> {
  await page.clock.install({ time: now })
  await page.goto('/frontend/planning')
  // The page is settled once it shows the timeline, or says why it cannot.
  await expect(
    timeline(page)
      .or(page.locator('[data-slot="planning-forbidden"]'))
      .or(page.locator('[data-slot="planning-load-error"]'))
      .or(page.locator('[data-slot="planning-no-cards"]'))
      .or(page.getByRole('heading', { name: 'Access Denied' }))
  ).toBeVisible({ timeout: 20_000 })
}

export const timeline = (page: Page): Locator => page.getByRole('region', { name: /^GPU planning/ })

export const scaleOption = (page: Page, scale: 'Hour' | 'Day' | 'Week' | 'Month'): Locator =>
  page.getByRole('group', { name: 'Time scale' }).getByRole('button', { name: scale, exact: true })

export async function setScale(page: Page, scale: 'Hour' | 'Day' | 'Week' | 'Month') {
  await scaleOption(page, scale).click()
  await expect(scaleOption(page, scale)).toHaveAttribute('aria-pressed', 'true')
}

export async function pickDate(page: Page, dropdown: 'Day' | 'Month' | 'Year', option: string) {
  await timeline(page).getByRole('combobox', { name: dropdown, exact: true }).click()
  await page.getByRole('option', { name: option, exact: true }).click()
}

export const cardRow = (page: Page, name: string): Locator =>
  page.locator('[data-slot="timeline-row"]').filter({
    has: page.locator('[data-slot="timeline-row-label"]').getByText(name, { exact: true })
  })

const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

/** Every bar of a profile: a bar is a button named `<profile>, <range>`. */
export const bars = (page: Page, profile: string): Locator =>
  page.getByRole('button', { name: new RegExp(`^${escape(profile)}, `) })

export const bar = (
  scope: Page | Locator,
  profile: string,
  start: Date,
  end: Date,
  now: Date
): Locator =>
  scope.getByRole('button', { name: `${profile}, ${rangeLabel(start, end, now)}`, exact: true })

/** How the timeline prints a range in en-US and UTC, with the year when it is not `now`'s. */
export function rangeLabel(start: Date, end: Date, now: Date): string {
  const year = now.getUTCFullYear()
  const withYear = start.getUTCFullYear() !== year || end.getUTCFullYear() !== year
  const day = new Intl.DateTimeFormat('en-US', {
    day: 'numeric',
    month: 'short',
    timeZone: 'UTC',
    ...(withYear && { year: 'numeric' })
  })
  const time = new Intl.DateTimeFormat('en-US', {
    hour: '2-digit',
    minute: '2-digit',
    timeZone: 'UTC'
  })
  if (start.toISOString().slice(0, 10) === end.toISOString().slice(0, 10)) {
    return `${day.format(start)}, ${time.format(start)} – ${time.format(end)}`
  }
  return `${day.format(start)} ${time.format(start)} – ${day.format(end)} ${time.format(end)}`
}

export const confirmDate = (date: Date): string =>
  new Intl.DateTimeFormat('en-US', {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone: 'UTC'
  }).format(date)

const grid = (page: Page) => page.locator('[data-slot="timeline-grid"]')
export const nowLine = (page: Page): Locator => page.locator('[data-slot="timeline-now-indicator"]')

export async function box(locator: Locator) {
  const found = await locator.boundingBox()
  if (!found) throw new Error(`${String(locator)} has no box`)
  return found
}

/** Whether the dates the timeline shows include part of `target`. */
export async function inShownDates(page: Page, target: Locator): Promise<boolean> {
  const view = await box(grid(page))
  const shape = await target.boundingBox()
  if (!shape) return false
  return shape.x + shape.width > view.x + LABEL_WIDTH && shape.x < view.x + view.width
}

/** Scrolls the card's row into the timeline's height, without moving its dates. */
export async function showRow(page: Page, name: string) {
  await cardRow(page, name).locator('[data-slot="timeline-row-label"]').scrollIntoViewIfNeeded()
}

/** Scrolls the timeline with the mouse wheel until the now line is in the middle of the dates. */
export async function centerNow(page: Page) {
  const view = await box(grid(page))
  const middle = view.x + LABEL_WIDTH + (view.width - LABEL_WIDTH) / 2
  const line = await box(nowLine(page))
  await page.mouse.move(view.x + view.width / 2, view.y + 20)
  await page.mouse.wheel(line.x - middle, 0)
  await expect
    .poll(async () => Math.abs((await box(nowLine(page))).x - middle))
    .toBeLessThan(LABEL_WIDTH / 4)
}

/** The horizontal position of a date, measured from the now line, at the scale on screen. */
export async function axis(
  page: Page,
  now: Date,
  scale: keyof typeof COLUMN
): Promise<(date: Date) => number> {
  const line = await box(nowLine(page))
  const origin = line.x + line.width / 2
  const unit = scale === 'Hour' ? HOUR : DAY
  return (date) => origin + ((date.getTime() - now.getTime()) / unit) * COLUMN[scale]
}

export async function rowMiddle(page: Page, name: string): Promise<number> {
  const row = await box(cardRow(page, name).locator('[data-slot="timeline-track"]'))
  return row.y + row.height / 2
}

export async function centerOf(locator: Locator): Promise<{ x: number; y: number }> {
  const shape = await box(locator)
  return { x: shape.x + shape.width / 2, y: shape.y + shape.height / 2 }
}

export async function drag(
  page: Page,
  from: { x: number; y: number },
  to: { x: number; y: number }
): Promise<void> {
  await page.mouse.move(from.x, from.y)
  await page.mouse.down()
  await page.mouse.move(to.x, to.y, { steps: 10 })
  await page.mouse.up()
}

export const planModal = (page: Page, title: 'New plan' | 'Plan'): Locator =>
  page.getByRole('dialog', { name: title })

export const confirmation = (page: Page, title: string): Locator =>
  page.getByRole('alertdialog', { name: title })

export const dateField = (
  dialog: Locator,
  label: 'Start date' | 'Start time' | 'End date' | 'End time'
): Locator => dialog.getByLabel(new RegExp(`^${label}`))

export const cardField = (dialog: Locator): Locator =>
  dialog.getByRole('combobox', { name: /^GPU card/ })
export const profileField = (dialog: Locator): Locator =>
  dialog.getByRole('combobox', { name: /^Profile/ })

const day = (date: Date) => date.toISOString().slice(0, 10)
const clock = (date: Date) => date.toISOString().slice(11, 16)

export async function pickCard(page: Page, dialog: Locator, name: string) {
  await cardField(dialog).click()
  await page.getByRole('option', { name, exact: true }).click()
}

export async function setDates(dialog: Locator, start: Date, end: Date) {
  await setStart(dialog, start)
  await setEnd(dialog, end)
}

export async function setStart(dialog: Locator, start: Date) {
  await dateField(dialog, 'Start date').fill(day(start))
  await dateField(dialog, 'Start time').fill(clock(start))
}

export async function setEnd(dialog: Locator, end: Date) {
  await dateField(dialog, 'End date').fill(day(end))
  await dateField(dialog, 'End time').fill(clock(end))
}

export async function expectDates(dialog: Locator, start: Date, end: Date) {
  await expect(dateField(dialog, 'Start date')).toHaveValue(day(start))
  await expect(dateField(dialog, 'Start time')).toHaveValue(clock(start))
  await expect(dateField(dialog, 'End date')).toHaveValue(day(end))
  await expect(dateField(dialog, 'End time')).toHaveValue(clock(end))
}

/** How the API stores a plan asked for `start` → `end`: the end a second before the mark. */
export const stored = (start: Date, end: Date): string =>
  `${start.toISOString()} → ${new Date(end.getTime() - 1000).toISOString()}`

export async function storedPlans(world: BookingWorld, gpu: GpuProfile): Promise<string[]> {
  return (await world.plans(gpu))
    .map((plan) => `${new Date(plan.start).toISOString()} → ${new Date(plan.end).toISOString()}`)
    .sort()
}

/** Collects the requests that change plans, to show that a refused change sends none. */
export function planChanges(page: Page): Request[] {
  const sent: Request[] = []
  page.on('request', (request) => {
    const url = new URL(request.url()).pathname
    if (
      request.method() !== 'GET' &&
      (url.startsWith('/api/v4/item/planning') ||
        url.startsWith('/api/v4/item/reservables-planner/'))
    ) {
      sent.push(request)
    }
  })
  return sent
}

import { expect, type Locator, type Page } from '@playwright/test'
import { anchor } from '../../fixtures/time'

export const USE = { timezoneId: 'UTC', locale: 'en-US' } as const

/** Pins the browser clock to the anchor, then opens a booking page. */
export async function openBooking(
  page: Page,
  type: 'desktop' | 'deployment',
  id: string,
  base = anchor()
): Promise<void> {
  await page.clock.install({ time: base })
  await page.goto(`/frontend/bookings/${type}/${id}`)
  // The page is settled once it shows a calendar, or says why it cannot.
  await expect(
    page
      .locator('[data-slot="scheduler-heading"]')
      .or(page.locator('[data-slot="booking-no-gpu-profile"]'))
      .or(page.locator('[data-slot="booking-load-error"]'))
      .or(page.getByRole('heading', { name: 'Access Denied' }))
  ).toBeVisible({ timeout: 20_000 })
}

/** Background cards (availability windows) of one kind, whose time range reads `text`. */
export const windowCards = (page: Page, title: string, text?: string): Locator => {
  // A card's title and range are separate elements with no space between their texts.
  const cards = backgroundCards(page).filter({ hasText: title })
  return text === undefined ? cards : cards.filter({ hasText: text })
}

export const bookingCards = (page: Page): Locator =>
  page.locator('[data-slot="scheduler-event"]:not([data-background])')
export const backgroundCards = (page: Page): Locator =>
  page.locator('[data-slot="scheduler-event"][data-background]')
export const noPlanCards = (page: Page): Locator =>
  backgroundCards(page).filter({ hasText: 'No plan' })
export const fullCards = (page: Page): Locator =>
  backgroundCards(page).filter({ hasText: 'Fully booked' })

/**
 * The band of the viewport where a drag over the calendar of `locator` can happen. When the
 * calendar has room it scrolls on its own: the band is then its box, below its sticky headers.
 * Otherwise the page scrolls, and the band is the whole viewport. `middle` is where to turn the
 * wheel so that it scrolls the right one.
 */
export async function dragArea(
  locator: Locator
): Promise<{ top: number; bottom: number; middle: number }> {
  return locator.evaluate((element) => {
    let top = 0
    let bottom = window.innerHeight
    for (let node = element.parentElement; node; node = node.parentElement) {
      if (!/auto|scroll/.test(getComputedStyle(node).overflowY)) continue
      if (node.scrollHeight <= node.clientHeight) continue
      const box = node.getBoundingClientRect()
      top = Math.max(top, box.top)
      bottom = Math.min(bottom, box.bottom)
      for (const child of Array.from(node.children))
        if (getComputedStyle(child).position === 'sticky')
          top = Math.max(top, child.getBoundingClientRect().bottom)
      break
    }
    return { top, bottom, middle: (top + bottom) / 2 }
  })
}

/**
 * A card is read as the lines of its text joined by spaces: `Title 09:00 AM – 11:00 AM`.
 * They are read one by one: the text of their wrapper runs them together.
 */
export const cardText = async (card: Locator): Promise<string> =>
  (await card.locator(':scope > [data-slot="scheduler-event-text"] > *').allTextContents())
    .map((part) => part.trim())
    .filter(Boolean)
    .join(' ')

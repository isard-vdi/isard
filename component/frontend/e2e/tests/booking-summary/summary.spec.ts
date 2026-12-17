// spec: specs/booking-summary.md
// seed: tests/seed.spec.ts

import { checkA11y, injectAxe } from 'axe-playwright'
import { test, expect } from '../../fixtures'
import { anchor, at } from '../../fixtures/time'
import { USE, bookingCards, openBooking } from '../bookings/helpers'
import type { Page } from '@playwright/test'

test.use(USE)

const rule = (userId: string) => ({
  priority: 500,
  forbidTime: 0,
  maxTime: 120,
  maxItems: 6,
  userIds: [userId]
})

async function openSummary(page: Page, base: Date): Promise<void> {
  await page.clock.install({ time: base })
  await page.goto('/frontend/bookings/summary')
  await expect(
    page
      .locator('[data-slot="scheduler-heading"]')
      .or(page.locator('[data-slot="booking-summary-load-error"]'))
  ).toBeVisible({ timeout: 20_000 })
}

const edgeColor = (card: ReturnType<typeof bookingCards>) =>
  card.first().evaluate((element) => getComputedStyle(element).borderLeftColor)

test.describe('Bookings summary', () => {
  test('1. The bookings of two desktops show in one calendar', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const first = await world.desktop(owner, 'alpha', gpu)
    const second = await world.desktop(owner, 'beta', gpu)
    await world.booking(owner, 'desktop', first, at(base, 0, 8), at(base, 0, 9), 'One')
    await world.booking(owner, 'desktop', second, at(base, 0, 12), at(base, 0, 13), 'Two')

    await signIn(owner)
    await openSummary(page, base)

    await expect(bookingCards(page)).toHaveCount(2)
    await expect(bookingCards(page).filter({ hasText: `e2e ${world.tag} alpha` })).toHaveCount(1)
    await expect(bookingCards(page).filter({ hasText: `e2e ${world.tag} beta` })).toHaveCount(1)
  })

  test('2. A desktop keeps its colour in the summary, the filter and its bookings page', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'tinted', gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 8), at(base, 0, 9), 'First')
    await world.booking(owner, 'desktop', desktop, at(base, 0, 12), at(base, 0, 13), 'Second')

    await signIn(owner)
    await openSummary(page, base)
    await expect(bookingCards(page)).toHaveCount(2)
    const cards = bookingCards(page)
    const summaryColor = await edgeColor(cards)
    expect(await cards.nth(1).evaluate((el) => getComputedStyle(el).borderLeftColor)).toBe(
      summaryColor
    )

    const swatch = page
      .getByRole('combobox', { name: 'Show bookings of' })
      .locator('[data-slot="searchable-tag-swatch"]')
    expect(await swatch.evaluate((el) => getComputedStyle(el).backgroundColor)).toBe(summaryColor)

    await openBooking(page, 'desktop', desktop, base)
    await expect(bookingCards(page)).toHaveCount(2)
    expect(await edgeColor(bookingCards(page))).toBe(summaryColor)
    const heading = page.locator('[data-slot="booking-item-swatch"]')
    expect(await heading.evaluate((el) => getComputedStyle(el).backgroundColor)).toBe(summaryColor)
  })

  test('3. The filter lists each desktop and deployment with bookings, grouped', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const member = await sessionAs('manager')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: ['advanced', 'manager'], users: false }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'solo', gpu)
    const deployment = await world.deployment(owner, 'group', [member.userId], gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 8), at(base, 0, 9), 'D')
    await world.booking(owner, 'deployment', deployment, at(base, 0, 12), at(base, 0, 13), 'G')

    await signIn(owner)
    await openSummary(page, base)

    const filter = page.getByRole('combobox', { name: 'Show bookings of' })
    await filter.click()
    await expect(page.getByRole('group', { name: 'Desktops' })).toContainText(`solo`)
    await expect(page.getByRole('group', { name: 'Deployments' })).toContainText(`group`)
  })

  test("4. Clicking a booking opens its details and a link to the desktop's bookings", async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'details', gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 8), at(base, 0, 9), 'Lab')

    await signIn(owner)
    await openSummary(page, base)
    await bookingCards(page).click()

    const dialog = page.getByRole('dialog', { name: 'Booking' })
    await expect(dialog).toBeVisible()
    await expect(dialog.getByLabel('Title')).toHaveValue(`e2e ${world.tag} Lab`)
    await expect(dialog).toContainText(`e2e ${world.tag} details`)

    await expect(dialog.locator('[data-slot="booking-summary-item-icon"]')).toHaveAttribute(
      'data-kind',
      'desktop'
    )
    await dialog.getByRole('link', { name: 'Open desktop bookings' }).click()
    await expect(page).toHaveURL(new RegExp(`/bookings/desktop/${desktop}$`))
    await expect(page.locator('[data-slot="scheduler-heading"]')).toBeVisible()
  })

  test('5. Delete removes the booking from the summary', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'delete', gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 8), at(base, 0, 9), 'Doomed')
    await world.booking(owner, 'desktop', desktop, at(base, 0, 12), at(base, 0, 13), 'Kept')

    await signIn(owner)
    await openSummary(page, base)
    await expect(bookingCards(page)).toHaveCount(2)
    await bookingCards(page).filter({ hasText: '08:00 AM' }).click()
    const dialog = page.getByRole('dialog', { name: 'Booking' })
    await expect(dialog.getByLabel('Title')).toHaveValue(`e2e ${world.tag} Doomed`)
    await dialog.getByRole('button', { name: 'Delete' }).click()

    await expect(page.getByText('Booking deleted')).toBeVisible()
    await expect(dialog).toBeHidden()
    await expect(bookingCards(page)).toHaveCount(1)
  })

  test('6. A deployment booking names the deployment and links to its bookings', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const member = await sessionAs('manager')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: ['advanced', 'manager'], users: false }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const deployment = await world.deployment(owner, 'class', [member.userId], gpu)
    await world.booking(owner, 'deployment', deployment, at(base, 0, 8), at(base, 0, 9), 'Class')

    await signIn(owner)
    await openSummary(page, base)
    await expect(bookingCards(page)).toContainText(`e2e ${world.tag} class`)
    await bookingCards(page).click()

    await expect(
      page
        .getByRole('dialog', { name: 'Booking' })
        .locator('[data-slot="booking-summary-item-icon"]')
    ).toHaveAttribute('data-kind', 'deployment')
    await page
      .getByRole('dialog', { name: 'Booking' })
      .getByRole('link', { name: 'Open deployment bookings' })
      .click()
    await expect(page).toHaveURL(new RegExp(`/bookings/deployment/${deployment}$`))
  })

  test('7. A month without bookings says so', async ({ page, sessionAs, signIn }) => {
    const owner = await sessionAs('advanced')

    await signIn(owner)
    await openSummary(page, anchor())

    await expect(page.locator('[data-slot="booking-summary-empty"]')).toHaveText(
      'You have no bookings in this period.'
    )
    await expect(bookingCards(page)).toHaveCount(0)
  })

  test('8. A booking opens and closes with the keyboard', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'keys', gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 8), at(base, 0, 9), 'Keys')

    await signIn(owner)
    await openSummary(page, base)
    const card = bookingCards(page)
    await card.focus()
    await page.keyboard.press('Enter')

    const dialog = page.getByRole('dialog', { name: 'Booking' })
    await expect(dialog).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(dialog).toBeHidden()
    await expect(card).toBeFocused()
  })

  test('9. A cut title shows its full text and range in a tooltip', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const name = 'a desktop with a long name'
    const desktop = await world.desktop(owner, name, gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 8), at(base, 0, 9), 'Long')

    await signIn(owner)
    await page.setViewportSize({ width: 1024, height: 800 })
    await openSummary(page, base)
    await expect(bookingCards(page)).toHaveCount(1)

    await bookingCards(page).hover()
    const tooltip = page.getByRole('tooltip')
    await expect(tooltip).toContainText(`e2e ${world.tag} ${name}`)
    await expect(tooltip).toContainText('08:00 AM – 09:00 AM')
  })

  test('10. A title that fits shows no tooltip', async ({ page, world, sessionAs, signIn }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'ab', gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 8), at(base, 0, 10), 'Short')

    await signIn(owner)
    await page.setViewportSize({ width: 1600, height: 900 })
    await openSummary(page, base)
    await page.getByRole('button', { name: 'Day', exact: true }).click()
    await expect(bookingCards(page)).toHaveCount(1)

    await bookingCards(page).hover()
    await expect(page.getByRole('tooltip')).toHaveCount(0)
  })

  test('11. The item filter searches, hides and shows desktops', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const alpha = await world.desktop(owner, 'alpha', gpu)
    const beta = await world.desktop(owner, 'beta', gpu)
    await world.booking(owner, 'desktop', alpha, at(base, 0, 8), at(base, 0, 9), 'One')
    await world.booking(owner, 'desktop', beta, at(base, 0, 12), at(base, 0, 13), 'Two')

    await signIn(owner)
    await openSummary(page, base)
    await expect(bookingCards(page)).toHaveCount(2)

    const filter = page.getByRole('combobox', { name: 'Show bookings of' })
    await expect(filter).toContainText(`e2e ${world.tag} alpha`)
    await filter.click()
    await page.getByPlaceholder('Search').fill('alpha')
    await expect(page.getByRole('option')).toHaveCount(1)
    await page.getByRole('option', { name: `e2e ${world.tag} alpha` }).click()

    await expect(bookingCards(page)).toHaveCount(1)
    await expect(bookingCards(page)).toContainText(`e2e ${world.tag} beta`)

    await page.getByRole('option', { name: `e2e ${world.tag} alpha` }).click()
    await page.getByPlaceholder('Search').fill('')
    await expect(bookingCards(page)).toHaveCount(2)
  })

  test('12. Hiding every item says so', async ({ page, world, sessionAs, signIn }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'solo', gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 8), at(base, 0, 9), 'Only')

    await signIn(owner)
    await openSummary(page, base)
    await expect(bookingCards(page)).toHaveCount(1)

    await page.getByRole('button', { name: `Remove e2e ${world.tag} solo` }).click()
    await expect(bookingCards(page)).toHaveCount(0)
    await expect(page.locator('[data-slot="booking-summary-all-hidden"]')).toBeVisible()
  })

  test('13. The page has no WCAG 2 A or AA violation', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const one = await world.desktop(owner, 'axe1', gpu)
    const two = await world.desktop(owner, 'axe2', gpu)
    await world.booking(owner, 'desktop', one, at(base, 0, 8), at(base, 0, 9), 'A')
    await world.booking(owner, 'desktop', two, at(base, 0, 12), at(base, 0, 13), 'B')

    await signIn(owner)
    await openSummary(page, base)
    await expect(bookingCards(page)).toHaveCount(2)

    const options = {
      axeOptions: { runOnly: { type: 'tag' as const, values: ['wcag2a', 'wcag2aa', 'wcag21aa'] } },
      detailedReport: true,
      detailedReportOptions: { html: true }
    }
    await injectAxe(page)
    await checkA11y(page, 'main', options)

    await bookingCards(page).first().click()
    await expect(page.getByRole('dialog', { name: 'Booking' })).toBeVisible()
    await checkA11y(page, 'main', options)
  })

  test('14. Moving to another month keeps the calendar and the focus on Next', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'paging', gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 8), at(base, 0, 9), 'Paging')

    await signIn(owner)
    await openSummary(page, base)
    await expect(bookingCards(page)).toHaveCount(1)

    await page.route('**/api/v4/items/bookings**', async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 1_500))
      await route.continue()
    })
    const next = page.getByRole('button', { name: 'Next' })
    await next.click()
    // The next month's grid can still show the last days of this one, and the booking with them.
    await next.click()

    await expect(page.locator('[data-slot="booking-summary-loading"]')).toHaveCount(0)
    await expect(page.locator('[data-slot="scheduler-heading"]')).toBeVisible()
    await expect(next).toBeFocused()
    await expect(page.locator('[data-slot="booking-summary-empty"]')).toBeVisible()
  })

  for (const [n, who, sees] of [
    ['15', 'user', false],
    ['16', 'manager', true]
  ] as const) {
    test(`${n}. A deployment booking shows to a ${sees ? 'co-owner, who can delete it' : 'member, who cannot delete it'}`, async ({
      page,
      world,
      sessionAs,
      signIn
    }) => {
      const owner = await sessionAs('advanced')
      const other = await sessionAs(who)
      const base = anchor()
      const gpu = await world.gpuProfile({
        rules: [rule(owner.userId)],
        allowed: { roles: ['advanced', 'manager', 'user'], users: false }
      })
      await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
      const deployment = await world.deployment(
        owner,
        'class',
        [other.userId],
        gpu,
        sees ? [other.userId] : []
      )
      await world.booking(owner, 'deployment', deployment, at(base, 0, 8), at(base, 0, 9), 'Class')

      await signIn(other)
      await openSummary(page, base)

      await expect(bookingCards(page)).toHaveCount(1)
      await bookingCards(page).click()
      const dialog = page.getByRole('dialog', { name: 'Booking' })
      await expect(dialog.getByRole('button', { name: 'Delete' })).toHaveCount(sees ? 1 : 0)
      await expect(dialog.getByRole('link', { name: 'Open deployment bookings' })).toHaveCount(
        sees ? 1 : 0
      )
    })
  }

  test('17. A member who does not own the deployment can neither delete its booking nor open it', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('manager')
    const member = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId)],
      allowed: { roles: ['advanced', 'manager'], users: false }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const deployment = await world.deployment(owner, 'class', [member.userId], gpu)
    await world.booking(owner, 'deployment', deployment, at(base, 0, 8), at(base, 0, 9), 'Class')

    await signIn(member)
    await openSummary(page, base)
    await bookingCards(page).click()

    const dialog = page.getByRole('dialog', { name: 'Booking' })
    await expect(dialog).toBeVisible()
    await expect(dialog.getByRole('button', { name: 'Delete' })).toHaveCount(0)
    await expect(dialog.getByRole('link', { name: 'Open deployment bookings' })).toHaveCount(0)
  })
})

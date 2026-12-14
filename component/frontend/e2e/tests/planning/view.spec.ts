// spec: specs/planning.md
// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'
import { planningNow } from '../../fixtures/time'
import {
  CARD,
  HOUR,
  USE,
  bar,
  bars,
  cardRow,
  inShownDates,
  later,
  nowLine,
  openPlanning,
  pickDate,
  rangeLabel,
  scaleOption,
  setScale,
  timeline
} from './helpers'

test.use(USE)

const monthName = (date: Date) =>
  new Intl.DateTimeFormat('en-US', { month: 'long', timeZone: 'UTC' }).format(date)

test.describe('Planning: viewing', () => {
  test('1. An administrator reaches the page from the sidebar', async ({
    page,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    await signIn(admin)
    await page.clock.install({ time: planningNow() })
    await page.goto('/frontend/desktops')

    await page.getByRole('button', { name: 'Bookings', exact: true }).click()
    await page.getByRole('link', { name: 'Planning', exact: true }).click()

    await expect(page).toHaveURL(/\/frontend\/planning$/)
    await expect(page.getByRole('heading', { name: 'Planning', exact: true })).toBeVisible()
    await expect(
      page.getByText('Choose which profile each GPU card offers, and when')
    ).toBeVisible()
    const region = timeline(page)
    await expect(region.getByRole('button', { name: 'Today' })).toBeVisible()
    await expect(region.getByRole('combobox', { name: 'Month', exact: true })).toBeVisible()
    await expect(region.getByRole('combobox', { name: 'Year', exact: true })).toBeVisible()
    await expect(scaleOption(page, 'Day')).toHaveAttribute('aria-pressed', 'true')
  })

  test('2. Each card is a row, and each plan a bar with its profile, dates and units', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    const b = await world.gpuProfile(CARD)
    const first: [Date, Date] = [later(now, HOUR), later(now, 3 * HOUR)]
    const windows: [Date, Date][] = [first, [later(now, 26 * HOUR), later(now, 30 * HOUR)]]
    for (const [start, end] of windows) await world.plan(a, start, end)
    const units = new Map(
      (await world.plans(a)).map((plan) => [new Date(plan.start).getTime(), plan.units])
    )

    await signIn(admin)
    await openPlanning(page, now)

    const row = cardRow(page, a.name)
    await expect(row).toContainText('NVIDIA L40S')
    await expect(row.getByRole('button')).toHaveCount(2)
    for (const [start, end] of windows) {
      await expect(bar(row, a.vgpuId, start, end, now)).toContainText(
        `${units.get(start.getTime())} units`
      )
    }
    await bar(row, a.vgpuId, ...first, now).hover()
    const tooltip = page.getByRole('tooltip')
    await expect(tooltip).toContainText(a.vgpuId)
    await expect(tooltip).toContainText(
      `${rangeLabel(...first, now)} · ${units.get(first[0].getTime())} units`
    )
    await expect(cardRow(page, b.name)).toBeVisible()
    await expect(cardRow(page, b.name).getByRole('button')).toHaveCount(0)
  })

  test('3. A finished plan is greyed out; running and upcoming plans are not', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    const finished: [Date, Date] = [later(now, -50 * 60_000), later(now, -30 * 60_000)]
    const running: [Date, Date] = [later(now, -20 * 60_000), later(now, 2 * HOUR)]
    const upcoming: [Date, Date] = [later(now, 3 * HOUR), later(now, 5 * HOUR)]
    for (const [start, end] of [finished, running, upcoming]) await world.plan(a, start, end)

    await signIn(admin)
    await openPlanning(page, now)

    await expect(bar(page, a.vgpuId, ...finished, now)).toHaveAttribute('data-variant', 'muted')
    await expect(bar(page, a.vgpuId, ...running, now)).toHaveAttribute('data-variant', 'default')
    await expect(bar(page, a.vgpuId, ...upcoming, now)).toHaveAttribute('data-variant', 'default')
  })

  test('4. The time scale sets the columns and the date dropdowns', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    await world.plan(a, later(now, HOUR), later(now, 3 * HOUR))

    await signIn(admin)
    await openPlanning(page, now)

    const scales = ['Hour', 'Day', 'Week', 'Month'] as const
    const dropdowns = ['Day', 'Month', 'Year'] as const
    async function expectScale(scale: (typeof scales)[number], shown: readonly string[]) {
      for (const other of scales) {
        await expect(scaleOption(page, other)).toHaveAttribute(
          'aria-pressed',
          String(other === scale)
        )
      }
      for (const dropdown of dropdowns.filter((name) => shown.includes(name))) {
        await expect(
          timeline(page).getByRole('combobox', { name: dropdown, exact: true })
        ).toBeVisible()
      }
      for (const dropdown of dropdowns.filter((name) => !shown.includes(name))) {
        await expect(
          timeline(page).getByRole('combobox', { name: dropdown, exact: true })
        ).toHaveCount(0)
      }
      await expect(cardRow(page, a.name).getByRole('button')).toHaveCount(1)
      await expect(bars(page, a.vgpuId)).toBeVisible()
    }

    await expectScale('Day', ['Month', 'Year'])
    const switches = [
      ['Hour', ['Day', 'Month', 'Year']],
      ['Week', ['Month', 'Year']],
      ['Month', ['Year']]
    ] as const
    for (const [scale, shown] of switches) {
      await setScale(page, scale)
      await expectScale(scale, shown)
    }
  })

  test('5. The date dropdowns and Today move the view', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    const start = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() + 2, 10, 10))
    await world.plan(a, start, later(start, 4 * HOUR))

    await signIn(admin)
    await openPlanning(page, now)

    const plan = bars(page, a.vgpuId)
    await expect(plan).toHaveCount(1)
    await expect.poll(() => inShownDates(page, plan)).toBe(false)

    await pickDate(page, 'Month', monthName(start))
    await pickDate(page, 'Year', String(start.getUTCFullYear()))
    await expect.poll(() => inShownDates(page, plan)).toBe(true)

    await timeline(page).getByRole('button', { name: 'Today' }).click()
    await expect.poll(() => inShownDates(page, plan)).toBe(false)
    await expect.poll(() => inShownDates(page, nowLine(page))).toBe(true)
  })

  test('6. A plan outside the loaded dates is fetched when the view reaches it', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    const start = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() + 1, 20, 10))
    const end = later(start, 2 * HOUR)
    await world.plan(a, start, end)

    await signIn(admin)
    await openPlanning(page, now)
    await setScale(page, 'Hour')
    await expect(cardRow(page, a.name)).toBeVisible()
    await expect(bars(page, a.vgpuId)).toHaveCount(0)

    const fetched = page.waitForRequest((request) => {
      const url = new URL(request.url())
      if (url.pathname !== `/api/v4/items/planning/${a.gpuId}`) return false
      const from = new Date(url.searchParams.get('start') ?? '')
      const to = new Date(url.searchParams.get('end') ?? '')
      return from <= start && to >= end
    })
    await pickDate(page, 'Year', String(start.getUTCFullYear()))
    await pickDate(page, 'Month', monthName(start))
    await pickDate(page, 'Day', '20')
    await fetched

    const plan = bar(page, a.vgpuId, start, end, now)
    await expect(plan).toBeVisible()
    await expect.poll(() => inShownDates(page, plan)).toBe(true)
  })

  test('7. A manager without the plannings permission is sent to the access denied page', async ({
    page,
    sessionAs,
    signIn
  }) => {
    const manager = await sessionAs('manager')
    await signIn(manager)
    const cards = page.waitForResponse((response) =>
      response.url().includes('/api/v4/items/reservables/gpus')
    )
    await openPlanning(page, planningNow())

    expect((await cards).status()).toBe(403)
    await expect(page).toHaveURL(/\/error\/403$/)
    await expect(page.getByRole('heading', { name: 'Access Denied' })).toBeVisible()
  })

  test('8. A user is sent to the access denied page', async ({ page, sessionAs, signIn }) => {
    const user = await sessionAs('user')
    await signIn(user)
    await openPlanning(page, planningNow())

    await expect(page).toHaveURL(/\/error\/403$/)
    await expect(page.getByRole('heading', { name: 'Access Denied' })).toBeVisible()
  })

  test('9. The card list fails to load: the page says so and retries (stubbed)', async ({
    page,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const cards = '**/api/v4/items/reservables/gpus*'
    let asked = 0
    // A 403 or 500 would take the whole app to its error page, not reach the planning page.
    await page.route(cards, async (route) => {
      asked++
      await route.abort('failed')
    })
    await signIn(admin)
    await openPlanning(page, planningNow())

    const error = page.locator('[data-slot="planning-load-error"]')
    await expect(error).toContainText('Error loading data')
    const retry = error.getByRole('button', { name: 'Retry' })
    await retry.click()
    await expect.poll(() => asked).toBe(2)

    await page.unroute(cards)
    await retry.click()
    await expect(timeline(page)).toBeVisible()
  })

  test('10. There are no GPU cards (stubbed)', async ({ page, sessionAs, signIn }) => {
    const admin = await sessionAs('admin')
    await page.route('**/api/v4/items/reservables/gpus*', (route) =>
      route.fulfill({ status: 200, json: { items: [] } })
    )
    await signIn(admin)
    await openPlanning(page, planningNow())

    const state = page.locator('[data-slot="planning-no-cards"]')
    await expect(state.locator('img')).toHaveAttribute('src', /templates-empty/)
    await expect(state).toContainText('No GPU cards')
    await expect(state).toContainText('There are no GPU cards you can plan yet.')
    await expect(timeline(page)).toHaveCount(0)
  })

  test('11. The plans fail to load: the rows stay, with an error and Retry (stubbed)', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    await world.plan(a, later(now, HOUR), later(now, 3 * HOUR))
    const plans = '**/api/v4/items/planning/**'
    await page.route(plans, (route) => route.abort('failed'))
    await signIn(admin)
    await openPlanning(page, now)

    await expect(cardRow(page, a.name)).toBeVisible()
    const error = page.locator('[data-slot="planning-plans-error"]')
    await expect(error).toContainText('Error loading data')
    await expect(bars(page, a.vgpuId)).toHaveCount(0)

    await page.unroute(plans)
    await error.getByRole('button', { name: 'Retry' }).click()
    await expect(bars(page, a.vgpuId)).toBeVisible()
    await expect(error).toBeHidden()
  })
})

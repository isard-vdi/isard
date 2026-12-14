// spec: specs/planning.md
// seed: tests/seed.spec.ts

import type { Page } from '@playwright/test'
import { test, expect } from '../../fixtures'
import { getAllBookings } from '../../../src/gen/oas/apiv4/sdk.gen'
import type { ApiSession } from '../../fixtures/api'
import { at, planningNow } from '../../fixtures/time'
import {
  CARD,
  HOUR,
  MINUTE,
  USE,
  axis,
  bar,
  box,
  cardRow,
  centerNow,
  centerOf,
  confirmDate,
  dateField,
  drag,
  expectDates,
  later,
  openPlanning,
  planChanges,
  planModal,
  setEnd,
  setScale,
  showRow,
  stored,
  storedPlans
} from './helpers'

test.use(USE)

const changeStep = (page: Page) => page.getByRole('dialog', { name: 'Change this plan?' })

const bookingIds = async (admin: ApiSession): Promise<string[]> =>
  ((await getAllBookings({ client: admin.sdk })).data as { id: string }[]).map(({ id }) => id)

const isUpdate = (url: string, planId: string) =>
  new URL(url).pathname.startsWith(`/api/v4/item/reservables-planner/${planId}/`)

test.describe('Planning: changing', () => {
  test('22. Changing the dates in the modal asks first, then moves the plan', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    const start = at(now, 1, 10)
    const end = at(now, 1, 14)
    const planId = await world.plan(a, start, at(now, 1, 12))
    await signIn(admin)
    await openPlanning(page, now)

    await bar(cardRow(page, a.name), a.vgpuId, start, at(now, 1, 12), now).click()
    const dialog = planModal(page, 'Plan')
    await setEnd(dialog, end)
    await dialog.getByRole('button', { name: 'Save' }).click()

    const ask = page.getByRole('dialog', { name: 'Change this plan?' })
    await expect(ask).toContainText(
      `The plan will run from ${confirmDate(start)} to ${confirmDate(end)}.`
    )
    await expect(ask.getByRole('alert')).toHaveText('No bookings are affected.')
    await expect(page.getByRole('alertdialog')).toHaveCount(0)
    const update = page.waitForRequest(
      (request) => request.method() === 'PUT' && isUpdate(request.url(), planId)
    )
    await ask.getByRole('button', { name: 'Change plan' }).click()
    await update

    await expect(page.getByText('Plan updated')).toBeVisible()
    await expect(dialog).toBeHidden()
    await expect(bar(cardRow(page, a.name), a.vgpuId, start, end, now)).toBeVisible()
    await expect.poll(() => storedPlans(world, a)).toEqual([stored(start, end)])
  })

  test('23. Dragging a bar opens the change step: closing it puts the plan back', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    const start = later(now, 2 * HOUR)
    const end = later(now, 4 * HOUR)
    await world.plan(a, start, end)
    await signIn(admin)
    await openPlanning(page, now)
    await setScale(page, 'Hour')
    await showRow(page, a.name)
    await centerNow(page)
    const row = cardRow(page, a.name)
    const ask = changeStep(page)
    const moved = [later(now, 4 * HOUR), later(now, 6 * HOUR)] as const

    const sent = planChanges(page)
    const from = await centerOf(bar(row, a.vgpuId, start, end, now))
    await drag(page, from, { x: from.x + 88, y: from.y })
    await expect(ask).toContainText(
      `The plan will run from ${confirmDate(moved[0])} to ${confirmDate(moved[1])}.`
    )
    await expect(ask.getByRole('alert')).toHaveText('No bookings are affected.')
    await expect(page.getByRole('alertdialog')).toHaveCount(0)
    await ask.getByRole('button', { name: 'Back' }).click()
    await expectDates(planModal(page, 'Plan'), ...moved)
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(bar(row, a.vgpuId, start, end, now)).toBeVisible()
    expect(sent).toHaveLength(0)

    await drag(page, from, { x: from.x + 88, y: from.y })
    await ask.getByRole('button', { name: 'Change plan' }).click()
    await expect(bar(row, a.vgpuId, ...moved, now)).toBeVisible()
    await expect.poll(() => storedPlans(world, a)).toEqual([stored(...moved)])
  })

  test('24. Stretching either edge resizes the plan after confirming', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    await world.plan(a, later(now, 3 * HOUR), later(now, 5 * HOUR))
    await signIn(admin)
    await openPlanning(page, now)
    await setScale(page, 'Hour')
    await showRow(page, a.name)
    await centerNow(page)
    const row = cardRow(page, a.name)
    const ask = changeStep(page)

    const longer = [later(now, 3 * HOUR), later(now, 6 * HOUR)] as const
    const endEdge = await centerOf(
      bar(row, a.vgpuId, later(now, 3 * HOUR), later(now, 5 * HOUR), now).locator(
        '[data-edge="end"]'
      )
    )
    await drag(page, endEdge, { x: endEdge.x + 44, y: endEdge.y })
    await ask.getByRole('button', { name: 'Change plan' }).click()
    await expect(bar(row, a.vgpuId, ...longer, now)).toBeVisible()
    await expect.poll(() => storedPlans(world, a)).toEqual([stored(...longer)])

    const earlier = [later(now, 2 * HOUR), later(now, 6 * HOUR)] as const
    const startEdge = await centerOf(
      bar(row, a.vgpuId, ...longer, now).locator('[data-edge="start"]')
    )
    await drag(page, startEdge, { x: startEdge.x - 44, y: startEdge.y })
    await ask.getByRole('button', { name: 'Change plan' }).click()
    await expect(bar(row, a.vgpuId, ...earlier, now)).toBeVisible()
    await expect.poll(() => storedPlans(world, a)).toEqual([stored(...earlier)])
  })

  test('25. A dragged bar stays in its row', async ({ page, world, sessionAs, signIn }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    const start = later(now, 2 * HOUR)
    const end = later(now, 4 * HOUR)
    await world.plan(a, start, end)
    await signIn(admin)
    await openPlanning(page, now)
    await setScale(page, 'Hour')
    await showRow(page, a.name)
    await centerNow(page)
    const row = cardRow(page, a.name)

    const from = await centerOf(bar(row, a.vgpuId, start, end, now))
    const { height } = await box(row)
    await drag(page, from, { x: from.x + 44, y: from.y + height })
    await changeStep(page).getByRole('button', { name: 'Change plan' }).click()

    const moved = [later(now, 3 * HOUR), later(now, 5 * HOUR)] as const
    await expect(bar(row, a.vgpuId, ...moved, now)).toBeVisible()
    await expect.poll(() => storedPlans(world, a)).toEqual([stored(...moved)])
  })

  test('26. A change onto another plan, or into the past, is refused', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    const p = [later(now, 2 * HOUR), later(now, 4 * HOUR)] as const
    const q = [later(now, 5 * HOUR), later(now, 7 * HOUR)] as const
    await world.plan(a, ...p)
    await world.plan(a, ...q)
    await signIn(admin)
    await openPlanning(page, now)
    await setScale(page, 'Hour')
    await showRow(page, a.name)
    await centerNow(page)
    const row = cardRow(page, a.name)
    const sent = planChanges(page)

    const from = await centerOf(bar(row, a.vgpuId, ...p, now))
    await drag(page, from, { x: from.x + 88, y: from.y })
    await expect(
      page.getByText('Another plan already uses this GPU card at that time.')
    ).toBeVisible()
    await expect(bar(row, a.vgpuId, ...p, now)).toBeVisible()

    const x = await axis(page, now, 'Hour')
    const startEdge = await centerOf(bar(row, a.vgpuId, ...p, now).locator('[data-edge="start"]'))
    await drag(page, startEdge, { x: x(later(now, -HOUR)), y: startEdge.y })
    await expect(page.getByText("A plan can't start in the past.")).toBeVisible()
    await expect(bar(row, a.vgpuId, ...p, now)).toBeVisible()

    await expect(page.getByRole('dialog')).toHaveCount(0)
    expect(sent).toHaveLength(0)
    expect(await storedPlans(world, a)).toEqual([stored(...p), stored(...q)])
  })

  test('27. A started plan only lets its end change', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    const start = later(now, -20 * MINUTE)
    const end = later(now, 2 * HOUR)
    await world.plan(a, start, end)
    await signIn(admin)
    await openPlanning(page, now)
    await setScale(page, 'Hour')
    await showRow(page, a.name)
    await centerNow(page)
    const plan = bar(cardRow(page, a.name), a.vgpuId, start, end, now)
    const sent = planChanges(page)

    await expect(plan.locator('[data-edge="start"]')).toHaveCount(0)
    await expect(plan.locator('[data-edge="end"]')).toHaveCount(1)
    const from = await centerOf(plan)
    await drag(page, from, { x: from.x + 88, y: from.y })
    await expect(plan).toBeVisible()

    await plan.click()
    const dialog = planModal(page, 'Plan')
    await expect(dialog).toContainText('This plan has already started, so only its end can change.')
    await expect(dateField(dialog, 'Start date')).toBeDisabled()
    await expect(dateField(dialog, 'Start time')).toBeDisabled()
    await expect(dateField(dialog, 'End date')).toBeEnabled()
    await expect(dateField(dialog, 'End time')).toBeEnabled()
    await expect(changeStep(page)).toHaveCount(0)
    expect(sent).toHaveLength(0)

    const longer = later(now, 3 * HOUR)
    await setEnd(dialog, longer)
    await dialog.getByRole('button', { name: 'Save' }).click()
    await page
      .getByRole('dialog', { name: 'Change this plan?' })
      .getByRole('button', { name: 'Change plan' })
      .click()
    await expect(dialog).toBeHidden()
    await expect.poll(() => storedPlans(world, a)).toEqual([stored(start, longer)])
  })

  test('28. A finished plan can only be deleted', async ({ page, world, sessionAs, signIn }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    const start = later(now, -50 * MINUTE)
    const end = later(now, -30 * MINUTE)
    await world.plan(a, start, end)
    await signIn(admin)
    await openPlanning(page, now)
    await setScale(page, 'Hour')
    await showRow(page, a.name)
    await centerNow(page)
    const plan = bar(cardRow(page, a.name), a.vgpuId, start, end, now)
    const sent = planChanges(page)

    const from = await centerOf(plan)
    await drag(page, from, { x: from.x + 88, y: from.y })
    await expect(plan).toBeVisible()

    await plan.click()
    const dialog = planModal(page, 'Plan')
    await expect(dialog).toContainText('This plan has finished, so it can only be deleted.')
    for (const field of ['Start date', 'Start time', 'End date', 'End time'] as const) {
      await expect(dateField(dialog, field)).toBeDisabled()
    }
    await expect(dialog.getByRole('combobox')).toHaveCount(2)
    for (const select of await dialog.getByRole('combobox').all()) {
      await expect(select).toBeDisabled()
    }
    await expect(dialog.getByRole('button', { name: 'Save' })).toHaveCount(0)
    await expect(changeStep(page)).toHaveCount(0)
    expect(sent).toHaveLength(0)

    await dialog.getByRole('button', { name: 'Delete' }).click()
    await page
      .getByRole('dialog', { name: 'Delete this plan?' })
      .getByRole('button', { name: 'Delete plan' })
      .click()
    await expect(dialog).toBeHidden()
    await expect.poll(() => storedPlans(world, a)).toEqual([])
  })

  test('29. Shortening a plan with bookings says which ones will be cancelled', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile({
      rules: [
        { priority: 500, forbidTime: 0, maxTime: 600, maxItems: 10, userIds: [admin.userId] }
      ],
      allowed: { roles: false, users: [admin.userId] }
    })
    const start = at(now, 1, 8)
    await world.plan(a, start, at(now, 1, 16))
    const desktop = await world.desktop(admin, 'planned', a)
    const early = await world.booking(
      admin,
      'desktop',
      desktop,
      at(now, 1, 9),
      at(now, 1, 10),
      'Early'
    )
    const late = await world.booking(
      admin,
      'desktop',
      desktop,
      at(now, 1, 14),
      at(now, 1, 15),
      'Late'
    )
    await signIn(admin)
    await openPlanning(page, now)

    await bar(cardRow(page, a.name), a.vgpuId, start, at(now, 1, 16), now).click()
    const dialog = planModal(page, 'Plan')
    await setEnd(dialog, at(now, 1, 12))
    await dialog.getByRole('button', { name: 'Save' }).click()
    const ask = page.getByRole('dialog', { name: 'Change this plan?' })
    await expect(ask.getByRole('alert')).toHaveText(
      '1 booking falls outside the new dates and will be cancelled.'
    )
    const table = ask.locator('[data-slot="planning-bookings-table"]')
    await expect(table).toContainText(`e2e ${world.tag} Late`)
    await expect(table).not.toContainText(`e2e ${world.tag} Early`)
    await ask.getByRole('button', { name: 'Change plan' }).click()

    await expect(page.getByText('Plan updated. 1 booking was cancelled.')).toBeVisible()
    await expect.poll(() => storedPlans(world, a)).toEqual([stored(start, at(now, 1, 12))])
    await expect
      .poll(async () => (await bookingIds(admin)).filter((id) => id === early || id === late))
      .toEqual([early])
  })
})

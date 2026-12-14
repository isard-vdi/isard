// spec: specs/planning.md
// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'
import { getAllBookings } from '../../../src/gen/oas/apiv4/sdk.gen'
import type { ApiSession } from '../../fixtures/api'
import { at, planningNow } from '../../fixtures/time'
import {
  CARD,
  USE,
  bar,
  cardField,
  cardRow,
  confirmDate,
  expectDates,
  openPlanning,
  planModal,
  profileField,
  storedPlans
} from './helpers'

test.use(USE)

const bookingIds = async (admin: ApiSession): Promise<string[]> =>
  ((await getAllBookings({ client: admin.sdk })).data as { id: string }[]).map(({ id }) => id)

test.describe('Planning: deleting', () => {
  test('19. Clicking a plan opens it, and Delete asks before removing it', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    const start = at(now, 1, 10)
    const end = at(now, 1, 12)
    const planId = await world.plan(a, start, end)
    await signIn(admin)
    await openPlanning(page, now)

    await bar(cardRow(page, a.name), a.vgpuId, start, end, now).click()
    const dialog = planModal(page, 'Plan')
    await expect(dialog).toHaveAccessibleDescription(a.name)
    await expect(cardField(dialog)).toHaveText(a.name)
    await expect(profileField(dialog)).toHaveText(a.vgpuId)
    await expectDates(dialog, start, end)

    const ask = page.getByRole('dialog', { name: 'Delete this plan?' })
    await dialog.getByRole('button', { name: 'Delete' }).click()
    await expect(ask.getByRole('alert')).toHaveText('It has no bookings.')
    await expect(page.getByRole('dialog')).toHaveCount(1)
    await expect(page.getByRole('alertdialog')).toHaveCount(0)
    await ask.getByRole('button', { name: 'Back' }).click()
    await expect(page.getByRole('dialog', { name: 'Plan', exact: true })).toBeVisible()
    await expectDates(dialog, start, end)
    expect(await storedPlans(world, a)).toHaveLength(1)

    await dialog.getByRole('button', { name: 'Delete' }).click()
    const removal = page.waitForRequest(
      (request) =>
        request.method() === 'DELETE' &&
        new URL(request.url()).pathname === `/api/v4/item/planning/${planId}`
    )
    await ask.getByRole('button', { name: 'Delete plan' }).click()
    await removal

    await expect(page.getByText('Plan deleted')).toBeVisible()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(cardRow(page, a.name).getByRole('button')).toHaveCount(0)
    await expect.poll(() => storedPlans(world, a)).toEqual([])
  })

  test('20. Deleting a plan with bookings lists the bookings it cancels', async ({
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
    const end = at(now, 1, 16)
    await world.plan(a, start, end)
    const desktop = await world.desktop(admin, 'planned', a)
    const bookings = [
      await world.booking(admin, 'desktop', desktop, at(now, 1, 9), at(now, 1, 10), 'Early'),
      await world.booking(admin, 'desktop', desktop, at(now, 1, 14), at(now, 1, 15), 'Late')
    ]
    await signIn(admin)
    await openPlanning(page, now)

    await bar(cardRow(page, a.name), a.vgpuId, start, end, now).click()
    const dialog = planModal(page, 'Plan')
    await expect(dialog).toContainText('Bookings in this plan: 2')
    await dialog.getByRole('button', { name: 'Delete' }).click()
    const ask = page.getByRole('dialog', { name: 'Delete this plan?' })
    await expect(ask.getByRole('alert')).toHaveText('Its 2 bookings will be cancelled.')
    const table = ask.locator('[data-slot="planning-bookings-table"]')
    for (const [title, from, to] of [
      ['Early', 9, 10],
      ['Late', 14, 15]
    ] as const) {
      await expect(table).toContainText(`e2e ${world.tag} ${title}`)
      await expect(table).toContainText(confirmDate(at(now, 1, from)))
      await expect(table).toContainText(confirmDate(at(now, 1, to)))
    }
    await expect(table).toContainText(admin.account.username)
    await expect(table).toContainText('Default')

    await table.getByRole('textbox', { name: 'Search bookings' }).fill('Late')
    await expect(table).toContainText(`e2e ${world.tag} Late`)
    await expect(table).not.toContainText(`e2e ${world.tag} Early`)
    await ask.getByRole('button', { name: 'Delete plan' }).click()

    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect.poll(() => storedPlans(world, a)).toEqual([])
    await expect
      .poll(async () => (await bookingIds(admin)).filter((id) => bookings.includes(id)))
      .toEqual([])
  })

  test('21. A plan opens from the keyboard', async ({ page, world, sessionAs, signIn }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    const start = at(now, 1, 10)
    const end = at(now, 1, 12)
    await world.plan(a, start, end)
    await signIn(admin)
    await openPlanning(page, now)

    await bar(cardRow(page, a.name), a.vgpuId, start, end, now).focus()
    await page.keyboard.press('Enter')

    const dialog = planModal(page, 'Plan')
    await expect(dialog).toHaveAccessibleDescription(a.name)
    await expectDates(dialog, start, end)
  })
})

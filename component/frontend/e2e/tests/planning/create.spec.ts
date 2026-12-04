// spec: specs/planning.md
// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'
import { at, planningNow } from '../../fixtures/time'
import {
  CARD,
  HOUR,
  MINUTE,
  USE,
  axis,
  bar,
  cardField,
  cardRow,
  centerNow,
  drag,
  expectDates,
  later,
  openPlanning,
  pickCard,
  planChanges,
  planModal,
  profileField,
  rowMiddle,
  setDates,
  setScale,
  showRow,
  stored,
  storedPlans,
  timeline
} from './helpers'

test.use(USE)

const isCreate = (url: string) => new URL(url).pathname === '/api/v4/item/planning'

test.describe('Planning: creating', () => {
  test.fail(true, 'The planning page has no plan creation yet')

  test('12. New plan creates a plan from the modal', async ({ page, world, sessionAs, signIn }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    await signIn(admin)
    await openPlanning(page, now)

    const newPlan = timeline(page).getByRole('button', { name: 'New plan' })
    const scales = page.getByRole('group', { name: 'Time scale' })
    expect((await newPlan.boundingBox())?.x).toBeGreaterThan((await scales.boundingBox())?.x ?? 0)
    await newPlan.click()

    const dialog = planModal(page, 'New plan')
    await expect(dialog).toBeVisible()
    await expect(cardField(dialog)).toHaveText('Select a GPU card')
    const next = later(now, 5 * MINUTE)
    await expectDates(dialog, next, later(next, HOUR))

    await pickCard(page, dialog, a.name)
    await expect(profileField(dialog)).toHaveText(a.vgpuId)
    const start = at(now, 1, 10)
    const end = at(now, 1, 12)
    await setDates(dialog, start, end)
    const create = page.waitForRequest((request) => isCreate(request.url()))
    await dialog.getByRole('button', { name: 'Create plan' }).click()

    expect((await create).postDataJSON()).toEqual({
      item_type: 'gpus',
      item_id: a.gpuId,
      subitem_id: a.vgpuId,
      start: start.toISOString(),
      end: end.toISOString()
    })
    await expect(page.getByText('Plan created')).toBeVisible()
    await expect(dialog).toBeHidden()
    await expect(bar(cardRow(page, a.name), a.vgpuId, start, end, now)).toBeVisible()
    await expect.poll(() => storedPlans(world, a)).toEqual([stored(start, end)])
  })

  test('13. Drawing a range on an empty part of a row opens the modal with it', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    await signIn(admin)
    await openPlanning(page, now)
    await setScale(page, 'Hour')
    await showRow(page, a.name)
    await centerNow(page)

    const x = await axis(page, now, 'Hour')
    const y = await rowMiddle(page, a.name)
    // Pressing floors to the hour; releasing rounds to fifteen minutes.
    await drag(
      page,
      { x: x(later(now, 2 * HOUR + 10 * MINUTE)), y },
      { x: x(later(now, 4 * HOUR + 3 * MINUTE)), y }
    )

    const start = later(now, 2 * HOUR)
    const end = later(now, 4 * HOUR)
    const dialog = planModal(page, 'New plan')
    await expect(cardField(dialog)).toHaveText(a.name)
    await expect(profileField(dialog)).toHaveText(a.vgpuId)
    await expectDates(dialog, start, end)
    await dialog.getByRole('button', { name: 'Create plan' }).click()

    await expect(dialog).toBeHidden()
    await expect(bar(cardRow(page, a.name), a.vgpuId, start, end, now)).toBeVisible()
    await expect.poll(() => storedPlans(world, a)).toEqual([stored(start, end)])
  })

  test('14. Clicking an empty day opens the modal for that day', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    await signIn(admin)
    await openPlanning(page, now)
    await showRow(page, a.name)

    const x = await axis(page, now, 'Day')
    await page.mouse.click(x(at(now, 1, 12)), await rowMiddle(page, a.name))

    const dialog = planModal(page, 'New plan')
    await expect(cardField(dialog)).toHaveText(a.name)
    await expect(profileField(dialog)).toHaveText(a.vgpuId)
    await expectDates(dialog, at(now, 1, 0), at(now, 2, 0))
  })

  test('15. A range drawn in the past moves to the next free time, with a warning', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    await signIn(admin)
    await openPlanning(page, now)
    await setScale(page, 'Hour')
    await showRow(page, a.name)
    await centerNow(page)

    const x = await axis(page, now, 'Hour')
    const y = await rowMiddle(page, a.name)
    await drag(
      page,
      { x: x(later(now, -3 * HOUR + 10 * MINUTE)), y },
      { x: x(later(now, -HOUR + 3 * MINUTE)), y }
    )

    const start = later(now, 5 * MINUTE)
    const end = later(start, 2 * HOUR)
    const dialog = planModal(page, 'New plan')
    await expectDates(dialog, start, end)
    await expect(dialog).toContainText(
      'The time you picked has already passed, so the plan now starts at the next available time. Check the dates before creating it.'
    )
    await dialog.getByRole('button', { name: 'Create plan' }).click()

    await expect(dialog).toBeHidden()
    await expect.poll(() => storedPlans(world, a)).toEqual([stored(start, end)])
  })

  test('16. Invalid dates are refused in the modal, without a request', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    await signIn(admin)
    await openPlanning(page, now)
    const sent = planChanges(page)
    const newPlan = timeline(page).getByRole('button', { name: 'New plan' })
    const dialog = planModal(page, 'New plan')

    await newPlan.click()
    await pickCard(page, dialog, a.name)
    const drafts: [Date, Date, string][] = [
      [at(now, 1, 12), at(now, 1, 10), 'The end must be after the start.'],
      [at(now, 1, 10), later(at(now, 1, 10), 3 * MINUTE), 'A plan must last at least 5 minutes.'],
      [later(now, -HOUR), later(now, HOUR), "A plan can't start in the past."]
    ]
    for (const [start, end, message] of drafts) {
      await setDates(dialog, start, end)
      await dialog.getByRole('button', { name: 'Create plan' }).click()
      await expect(dialog.getByRole('alert')).toHaveText(message)
    }

    await dialog.getByRole('button', { name: 'Cancel' }).click()
    await expect(dialog).toBeHidden()
    await newPlan.click()
    await dialog.getByRole('button', { name: 'Create plan' }).click()
    await expect(dialog.getByText('The field GPU card is required')).toBeVisible()
    await expect(dialog.getByText('The field Profile is required')).toBeVisible()

    await expect(dialog).toBeVisible()
    expect(sent).toHaveLength(0)
    expect(await storedPlans(world, a)).toEqual([])
  })

  test('17. A plan that overlaps another on the same card is refused before it is sent', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    await world.plan(a, at(now, 1, 10), at(now, 1, 12))
    await signIn(admin)
    await openPlanning(page, now)
    await expect(cardRow(page, a.name).getByRole('button')).toHaveCount(1)
    const sent = planChanges(page)

    await timeline(page).getByRole('button', { name: 'New plan' }).click()
    const dialog = planModal(page, 'New plan')
    await pickCard(page, dialog, a.name)
    await setDates(dialog, at(now, 1, 11), at(now, 1, 13))
    await dialog.getByRole('button', { name: 'Create plan' }).click()

    await expect(dialog.getByRole('alert')).toHaveText(
      'Another plan already uses this GPU card at that time.'
    )
    expect(sent).toHaveLength(0)
  })

  test('18. A refusal from the API shows in the modal', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const admin = await sessionAs('admin')
    const now = planningNow()
    const a = await world.gpuProfile(CARD)
    await signIn(admin)
    await openPlanning(page, now)
    await expect(cardRow(page, a.name)).toBeVisible()
    await world.plan(a, at(now, 1, 10), at(now, 1, 12))

    await timeline(page).getByRole('button', { name: 'New plan' }).click()
    const dialog = planModal(page, 'New plan')
    await pickCard(page, dialog, a.name)
    await setDates(dialog, at(now, 1, 11), at(now, 1, 13))
    const refused = page.waitForResponse((response) => isCreate(response.url()))
    await dialog.getByRole('button', { name: 'Create plan' }).click()

    expect((await refused).status()).toBe(409)
    await expect(dialog.getByRole('alert')).toHaveText(
      'Another plan already uses this GPU card at that time.'
    )
    await expect(dialog).toBeVisible()
    expect(await storedPlans(world, a)).toEqual([stored(at(now, 1, 10), at(now, 1, 12))])
  })
})

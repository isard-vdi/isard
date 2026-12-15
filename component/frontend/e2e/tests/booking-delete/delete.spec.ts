// spec: specs/booking-delete.md
// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'
import { anchor, at } from '../../fixtures/time'
import { USE, bookingCards, openBooking } from '../booking-create/helpers'

test.use(USE)

const rule = (userId: string) => ({
  priority: 500,
  forbidTime: 0,
  maxTime: 120,
  maxItems: 4,
  userIds: [userId]
})

test.describe('Delete a booking', () => {
  test('1. Clicking a booking that has started opens its fields, read only', async ({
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
    const desktop = await world.desktop(owner, 'details', gpu)
    await world.bookingNow(owner, desktop, 30, 'Lab')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, now)
    await bookingCards(page).click()

    const dialog = page.getByRole('dialog', { name: 'Booking' })
    await expect(dialog).toBeVisible()
    await expect(dialog.getByLabel('Title')).toHaveValue(`e2e ${world.tag} Lab`)
    for (const label of ['Title', 'Start date', 'Start time', 'End date', 'End time']) {
      await expect(dialog.getByLabel(label)).toHaveJSProperty('readOnly', true)
    }
    await expect(dialog.getByRole('button', { name: 'Save' })).toHaveCount(0)
  })

  test('2. Delete removes the booking from the calendar', async ({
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

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    await expect(bookingCards(page)).toHaveCount(1)
    await bookingCards(page).click()
    const dialog = page.getByRole('dialog', { name: 'Booking' })
    await dialog.getByRole('button', { name: 'Delete' }).click()

    await expect(page.getByText('Booking deleted')).toBeVisible()
    await expect(dialog).toBeHidden()
    await expect(bookingCards(page)).toHaveCount(0)
  })

  test('3. Cancel closes the modal and keeps the booking', async ({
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
    const desktop = await world.desktop(owner, 'keep', gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 8), at(base, 0, 9), 'Kept')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    await bookingCards(page).click()
    const dialog = page.getByRole('dialog', { name: 'Booking' })
    await dialog.getByRole('button', { name: 'Cancel' }).click()

    await expect(dialog).toBeHidden()
    await expect(bookingCards(page)).toHaveCount(1)
  })

  test('4. Deleting one booking leaves the others of the desktop', async ({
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
    const desktop = await world.desktop(owner, 'several', gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 8), at(base, 0, 9), 'First')
    await world.booking(owner, 'desktop', desktop, at(base, 0, 12), at(base, 0, 13), 'Second')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    await expect(bookingCards(page)).toHaveCount(2)
    await bookingCards(page).filter({ hasText: 'First' }).click()
    await page
      .getByRole('dialog', { name: 'Booking' })
      .getByRole('button', { name: 'Delete' })
      .click()

    await expect(bookingCards(page)).toHaveCount(1)
    await expect(bookingCards(page)).toContainText('Second')
  })

  test('5. A deployment owner deletes a deployment booking', async ({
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
    await openBooking(page, 'deployment', deployment, base)
    await expect(bookingCards(page)).toHaveCount(1)
    await bookingCards(page).click()
    await page
      .getByRole('dialog', { name: 'Booking' })
      .getByRole('button', { name: 'Delete' })
      .click()

    await expect(page.getByText('Booking deleted')).toBeVisible()
    await expect(bookingCards(page)).toHaveCount(0)
  })

  test('6. A deployment owner deletes a booking of a co-owner', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const coOwner = await sessionAs('manager')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [
        {
          priority: 500,
          forbidTime: 0,
          maxTime: 120,
          maxItems: 4,
          userIds: [owner.userId, coOwner.userId]
        }
      ],
      allowed: { roles: ['advanced', 'manager'], users: false }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const deployment = await world.deployment(owner, 'shared', [coOwner.userId], gpu, [
      coOwner.userId
    ])
    await world.booking(coOwner, 'deployment', deployment, at(base, 0, 8), at(base, 0, 9), 'Theirs')

    await signIn(owner)
    await openBooking(page, 'deployment', deployment, base)
    await expect(bookingCards(page)).toHaveCount(1)
    await bookingCards(page).click()
    await page
      .getByRole('dialog', { name: 'Booking' })
      .getByRole('button', { name: 'Delete' })
      .click()

    await expect(page.getByText('Booking deleted')).toBeVisible()
    await expect(bookingCards(page)).toHaveCount(0)
  })

  test('7. A booking that has already started can be deleted', async ({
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
    // It starts at the real time, which may be before the 06:00 the week view begins at.
    await page.getByRole('button', { name: 'Month' }).click()
    await expect(bookingCards(page)).toHaveCount(1)
    await bookingCards(page).click()
    await page
      .getByRole('dialog', { name: 'Booking' })
      .getByRole('button', { name: 'Delete' })
      .click()

    await expect(page.getByText('Booking deleted')).toBeVisible()
    await expect(bookingCards(page)).toHaveCount(0)
  })
})

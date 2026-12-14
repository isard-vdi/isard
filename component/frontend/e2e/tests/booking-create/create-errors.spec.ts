// spec: specs/booking-create.md
// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'
import { anchor, at } from '../../fixtures/time'
import { USE, bookingCards, dayOf, dragOver, openAddBooking, openBooking, submit } from './helpers'

test.use(USE)

const rule = (userId: string, maxTime = 120, maxItems = 4) => ({
  priority: 500,
  forbidTime: 0,
  maxTime,
  maxItems,
  userIds: [userId]
})

test.describe('Create a booking: errors', () => {
  test('6. A start in the past is refused by the form', async ({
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
    const desktop = await world.desktop(owner, 'past', gpu)

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const dialog = await openAddBooking(page)
    await dialog.getByLabel('Start date').fill(dayOf(at(base, -1, 0)))
    await submit(dialog)

    await expect(dialog.getByText("Can't create a booking in the past")).toBeVisible()
    await expect(dialog).toBeVisible()
    await expect(bookingCards(page)).toHaveCount(0)
  })

  test('7. An end before the start is refused by the form', async ({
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
    const desktop = await world.desktop(owner, 'reversed', gpu)

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const dialog = await openAddBooking(page)
    await dialog.getByLabel('End time').fill('05:00')
    await submit(dialog)

    await expect(
      dialog.getByText("The booking end time can't be before the start time")
    ).toBeVisible()
    await expect(bookingCards(page)).toHaveCount(0)
  })

  test('8. A booking shorter than five minutes is refused by the form', async ({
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
    const desktop = await world.desktop(owner, 'short', gpu)

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const dialog = await openAddBooking(page)
    await dialog.getByLabel('End time').fill('06:18')
    await submit(dialog)

    await expect(dialog.getByText('The booking must last at least 5 minutes')).toBeVisible()
    await expect(bookingCards(page)).toHaveCount(0)
  })

  test('9. A booking outside every plan window is refused by the server', async ({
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
    await world.plan(gpu, at(base, 0, 10), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'outside', gpu)

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const dialog = await openAddBooking(page)
    await submit(dialog)

    await expect(dialog.getByRole('alert')).toHaveText('The booking does not fit in requested date')
    await expect(dialog).toBeVisible()
    await expect(bookingCards(page)).toHaveCount(0)
  })

  test('10. A booking that overlaps one of the same desktop is refused by the server', async ({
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
    const desktop = await world.desktop(owner, 'overlap', gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 6.25), at(base, 0, 7.25), 'Taken')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    await expect(bookingCards(page)).toHaveCount(1)
    const dialog = await openAddBooking(page)
    await submit(dialog)

    await expect(dialog.getByRole('alert')).toHaveText(
      'Your booking overlaps with another booking on this GPU'
    )
    await expect(bookingCards(page)).toHaveCount(1)
  })

  test('11. A booking longer than the rule allows is refused by the server', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId, 30)],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'too long', gpu)

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const dialog = await openAddBooking(page)
    await dialog.getByLabel('End time').fill('08:15')
    await submit(dialog)

    await expect(dialog.getByRole('alert')).toHaveText(
      "You can't book the GPU for that long. Pick an earlier end time."
    )
    await expect(bookingCards(page)).toHaveCount(0)
  })

  test('12. A booking over the maximum number of bookings is refused by the server', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const base = anchor()
    const gpu = await world.gpuProfile({
      rules: [rule(owner.userId, 120, 1)],
      allowed: { roles: false, users: [owner.userId] }
    })
    await world.plan(gpu, at(base, 0, 6), at(base, 0, 20))
    const desktop = await world.desktop(owner, 'max items', gpu)
    await world.booking(owner, 'desktop', desktop, at(base, 0, 10), at(base, 0, 11), 'First')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const dialog = await openAddBooking(page)
    await submit(dialog)

    await expect(dialog.getByRole('alert')).toHaveText("You've exceeded the user maximum bookings")
    await expect(bookingCards(page)).toHaveCount(1)
  })

  test('14. A drag over a booking of the same desktop is refused with a message', async ({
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
    const desktop = await world.desktop(owner, 'dragover', gpu)
    const start = at(base, 0, 6.25)
    const end = at(base, 0, 7.25)
    await world.booking(owner, 'desktop', desktop, start, end, 'Taken')

    await signIn(owner)
    await openBooking(page, 'desktop', desktop, base)
    const taken = bookingCards(page).filter({ hasText: 'Taken' })
    await dragOver(page, taken, { start, end }, { from: at(base, 0, 8), to: at(base, 0, 6.5) })

    await expect(page.getByText('There is already a booking at this time.')).toBeVisible()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(bookingCards(page)).toHaveCount(1)
  })
})

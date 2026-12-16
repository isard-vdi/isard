import { describe, expect, it } from 'vitest'

import type { BookingSchedulerEvent } from './adapter'
import { daySlot } from './day-slot'

const day = new Date(2026, 5, 17)
const at = (hour: number, minute = 0, date = 17) => new Date(2026, 5, date, hour, minute)
const longAgo = at(0, 0, 1)

const event = (
  start: Date,
  end: Date,
  extra: Partial<BookingSchedulerEvent> = {}
): BookingSchedulerEvent => ({
  id: start.toISOString(),
  title: '',
  start,
  end,
  layer: 'availability',
  ...extra
})
const overridable = (start: Date, end: Date) => event(start, end, { overridable: true })
const full = (start: Date, end: Date) => event(start, end, { full: true })
const booking = (start: Date, end: Date) => event(start, end, { layer: 'bookings' })

const check = (events: BookingSchedulerEvent[], earliest = longAgo) =>
  daySlot(day, earliest, 60, events)

describe('daySlot', () => {
  it('proposes 09:00 when a plan covers the whole day', () => {
    expect(check([event(at(0, 0, 10), at(0, 0, 30))])).toEqual({ start: at(9), end: at(10) })
  })

  it.each([
    ['the first window after 09:00', [event(at(6), at(8)), event(at(14), at(18))], at(14)],
    ['an earlier window when none fits later', [event(at(6), at(8))], at(6)],
    [
      'a later window when the first is too short',
      [event(at(9), at(9, 30)), event(at(12), at(14))],
      at(12)
    ]
  ])('proposes %s', (_, events, start) => {
    expect(check(events)?.start).toEqual(start)
  })

  it('shortens the proposal when no window fits it', () => {
    expect(check([event(at(10), at(10, 30))])).toEqual({ start: at(10), end: at(10, 30) })
  })

  it('does not offer a window shorter than the minimum booking', () => {
    expect(check([event(at(10), at(10, 4))])).toBeUndefined()
  })

  it('starts no sooner than the earliest time allowed', () => {
    expect(check([event(at(8), at(20))], at(15, 30))?.start).toEqual(at(15, 30))
  })

  it('prefers a free window over one held by lower priority bookings', () => {
    expect(check([overridable(at(9), at(12)), event(at(15), at(18))])?.start).toEqual(at(15))
    expect(check([overridable(at(10), at(12))])?.start).toEqual(at(10))
  })

  it.each([
    ['full', [full(at(8), at(20))], longAgo],
    ['taken by a booking of the item', [booking(at(8), at(20))], longAgo],
    ['without a plan', [event(at(8, 0, 16), at(0)), event(at(0, 0, 18), at(8, 0, 18))], longAgo],
    ['before the earliest time allowed', [event(at(8), at(20, 0, 19))], at(0, 0, 18)],
    ['whose last window has passed', [event(at(8), at(10))], at(15)]
  ])('has no slot on a day %s', (_, events, earliest) => {
    expect(check(events, earliest)).toBeUndefined()
  })
})

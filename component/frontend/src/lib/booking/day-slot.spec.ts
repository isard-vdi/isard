import { describe, expect, it } from 'vitest'

import type { BookingSchedulerEvent } from './adapter'
import { daySlot, isClosedTime, lockedReason, timeSlot } from './day-slot'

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
    ['after a booking at 09:00', [booking(at(9), at(10))], at(10), at(11)],
    [
      'after the last of several bookings',
      [booking(at(11), at(12)), booking(at(8, 30), at(10, 30))],
      at(12),
      at(13)
    ],
    ['before a booking that takes the rest', [booking(at(9), at(20))], at(8), at(9)],
    [
      'in what is left when the length does not fit',
      [booking(at(8), at(19, 30))],
      at(19, 30),
      at(20)
    ]
  ])('proposes a time %s inside the same window', (_, bookings, start, end) => {
    expect(check([event(at(8), at(20)), ...bookings])).toEqual({ start, end })
  })

  it.each([
    ['full', [full(at(8), at(20))], longAgo],
    [
      'whose window the item has booked whole',
      [event(at(8), at(20)), booking(at(8), at(20))],
      longAgo
    ],
    ['taken by a booking of the item', [booking(at(8), at(20))], longAgo],
    ['without a plan', [event(at(8, 0, 16), at(0)), event(at(0, 0, 18), at(8, 0, 18))], longAgo],
    ['before the earliest time allowed', [event(at(8), at(20, 0, 19))], at(0, 0, 18)],
    ['whose last window has passed', [event(at(8), at(10))], at(15)]
  ])('has no slot on a day %s', (_, events, earliest) => {
    expect(check(events, earliest)).toBeUndefined()
  })
})

describe('timeSlot', () => {
  const events = [event(at(10), at(14)), full(at(15), at(16)), booking(at(12), at(13))]
  const slot = (start: Date, earliest = longAgo) => timeSlot(start, earliest, 60, events)

  it.each([
    ['for the length asked', at(10, 15), at(11, 15)],
    ['up to the next booking', at(11, 30), at(12)],
    ['up to the end of the window', at(13, 30), at(14)]
  ])('proposes a booking %s', (_, start, end) => {
    expect(slot(start)).toEqual({ start, end })
  })

  it.each([
    ['outside the windows', at(9), longAgo],
    ['at the end of a window', at(14), longAgo],
    ['in a full window', at(15), longAgo],
    ['inside a booking', at(12, 30), longAgo],
    ['before the earliest time allowed', at(10), at(10, 15)]
  ])('proposes nothing %s', (_, start, earliest) => {
    expect(slot(start, earliest)).toBeUndefined()
  })
})

describe('isClosedTime', () => {
  it('leaves open the windows with room and the bookings of the item', () => {
    const events = [event(at(10), at(12)), full(at(15), at(16)), booking(at(12), at(13))]
    const closed = [9, 10, 12, 13, 15].filter((hour) => isClosedTime(at(hour), events))
    expect(closed).toEqual([9, 13, 15])
  })
})

describe('lockedReason', () => {
  const events = [event(at(8), at(14)), full(at(15), at(16)), booking(at(14), at(15))]

  it.each([
    ['past', at(8)],
    ['advance', at(10, 15)],
    ['booked', at(14, 30)],
    ['full', at(15)],
    ['no-plan', at(17)]
  ])('tells a time is %s', (reason, date) => {
    expect(lockedReason(date, at(10), at(10, 45), events)).toBe(reason)
  })
})

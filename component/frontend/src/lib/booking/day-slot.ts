import { toDate } from '@/components/scheduler/helpers'
import type { BookingSchedulerEvent } from './adapter'
import { MINIMUM_BOOKING_MINUTES } from './schema'

export interface TimeRange {
  start: Date
  end: Date
}

// A plan may run all day long: propose working hours before the small ones.
const PREFERRED_HOUR = 9

const later = (a: Date, b: Date) => (a > b ? a : b)

/** Whether a plan window with room covers the time. */
const bookableWindowAt = (date: Date, events: BookingSchedulerEvent[]) =>
  events.find(
    (event) =>
      event.layer === 'availability' &&
      !event.full &&
      toDate(event.start) <= date &&
      toDate(event.end) > date
  )

/** Whether the time is outside every plan window with room and every booking of the item. */
export function isClosedTime(date: Date, events: BookingSchedulerEvent[]): boolean {
  return (
    !bookableWindowAt(date, events) &&
    !events.some(
      (event) =>
        event.layer === 'bookings' && toDate(event.start) <= date && toDate(event.end) > date
    )
  )
}

export type LockedReason = 'past' | 'booked' | 'full' | 'no-plan' | 'advance'

/** Why no booking can start at a time that `timeSlot` refuses. */
export function lockedReason(
  date: Date,
  now: Date,
  earliest: Date,
  events: BookingSchedulerEvent[]
): LockedReason {
  if (date < now) return 'past'
  const here = events.filter((event) => toDate(event.start) <= date && toDate(event.end) > date)
  if (here.some((event) => event.layer === 'bookings')) return 'booked'
  if (bookableWindowAt(date, here)) return date < earliest ? 'advance' : 'no-plan'
  return here.some((event) => event.full) ? 'full' : 'no-plan'
}

/**
 * Range to propose for a booking that starts exactly at `start`: `minutes` long, or up to the end
 * of the window or the next booking; undefined when none can start there.
 */
export function timeSlot(
  start: Date,
  earliest: Date,
  minutes: number,
  events: BookingSchedulerEvent[]
): TimeRange | undefined {
  const window = bookableWindowAt(start, events)
  if (!window || start < earliest) return undefined
  const bookings = events.filter((event) => event.layer === 'bookings' && toDate(event.end) > start)
  const end = Math.min(
    start.getTime() + minutes * 60_000,
    toDate(window.end).getTime(),
    ...bookings.map((event) => toDate(event.start).getTime())
  )
  if (end - start.getTime() < MINIMUM_BOOKING_MINUTES * 60_000) return undefined
  return { start, end: new Date(end) }
}

/** The parts of a range that no booking of the item takes. */
function freeParts(range: TimeRange, bookings: TimeRange[]): TimeRange[] {
  return bookings.reduce<TimeRange[]>(
    (parts, booking) =>
      parts.flatMap((part) => {
        if (booking.start >= part.end || booking.end <= part.start) return [part]
        return [
          { start: part.start, end: booking.start },
          { start: booking.end, end: part.end }
        ].filter(({ start, end }) => start < end)
      }),
    [range]
  )
}

/**
 * Range to propose for a booking that starts on `day`, not before `earliest`; undefined when none
 * can. `minutes` is the length to propose: a shorter slot is used only when no window of the day
 * fits it. Free windows go before those held by bookings of lower priority.
 */
export function daySlot(
  day: Date,
  earliest: Date,
  minutes: number,
  events: BookingSchedulerEvent[]
): TimeRange | undefined {
  const dayStart = new Date(day.getFullYear(), day.getMonth(), day.getDate())
  const dayEnd = new Date(day.getFullYear(), day.getMonth(), day.getDate() + 1)
  const from = later(dayStart, earliest)
  const preferred = new Date(dayStart)
  preferred.setHours(PREFERRED_HOUR)

  const toRange = (event: BookingSchedulerEvent): TimeRange => ({
    start: toDate(event.start),
    end: toDate(event.end)
  })
  // A window with room for more bookings also covers the item's own, which cannot overlap.
  const bookings = events.filter((event) => event.layer === 'bookings').map(toRange)
  const windows = events
    .filter((event) => event.layer === 'availability' && !event.full)
    .flatMap((event) =>
      freeParts(toRange(event), bookings).map((part) => ({
        ...part,
        overridable: !!event.overridable
      }))
    )
    .sort((a, b) => a.start.getTime() - b.start.getTime())

  for (const overridable of [false, true]) {
    const firstSlot = (since: Date, length: number): TimeRange | undefined =>
      windows
        .filter((window) => window.overridable === overridable)
        .map((window) => ({ start: later(window.start, since), end: window.end }))
        .find(
          ({ start, end }) => start < dayEnd && end.getTime() - start.getTime() >= length * 60_000
        )
    const whole = firstSlot(later(preferred, from), minutes) ?? firstSlot(from, minutes)
    if (whole) {
      return { start: whole.start, end: new Date(whole.start.getTime() + minutes * 60_000) }
    }
    const short = firstSlot(from, MINIMUM_BOOKING_MINUTES)
    if (short) return short
  }
  return undefined
}

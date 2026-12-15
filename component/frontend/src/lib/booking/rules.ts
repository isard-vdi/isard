import type { SchedulerChangeKind } from '@/components/scheduler'
import { toDate } from '@/components/scheduler/helpers'
import { MINIMUM_BOOKING_MINUTES } from './schema'

const MINUTE = 60_000

export type BookingRuleError =
  | 'locked'
  | 'too-soon'
  | 'end-before-start'
  | 'too-short'
  | 'too-long'
  | 'overlap'
  | 'full'

interface BookingSpan {
  id: string
  start: Date | string
  end: Date | string
}

interface BookingChange {
  start: Date
  end: Date
  now: Date
  /** The notice a booking needs, in minutes: the server refuses a start up to then. */
  leadMinutes: number
  /** The longest booking allowed, in minutes; zero when there is no limit. */
  maxMinutes: number
  /** The bookings of the item. */
  bookings: BookingSpan[]
  /** The times already taken by bookings this user cannot displace. */
  fullWindows?: { start: Date | string; end: Date | string }[]
  /** The booking being changed. */
  current: BookingSpan
}

/** A booking that starts within the notice can no longer change: the server refuses any edit. */
export const isBookingLocked = (start: Date, now: Date, leadMinutes: number): boolean =>
  start.getTime() <= now.getTime() + leadMinutes * MINUTE

export function validateBookingChange({
  start,
  end,
  now,
  leadMinutes,
  maxMinutes,
  bookings,
  fullWindows = [],
  current
}: BookingChange): BookingRuleError | null {
  if (isBookingLocked(toDate(current.start), now, leadMinutes)) return 'locked'
  if (isBookingLocked(start, now, leadMinutes)) return 'too-soon'
  if (end <= start) return 'end-before-start'
  const minutes = (end.getTime() - start.getTime()) / MINUTE
  if (minutes < MINIMUM_BOOKING_MINUTES) return 'too-short'
  if (maxMinutes > 0 && minutes > maxMinutes) return 'too-long'
  const overlaps = bookings.some(
    (other) => other.id !== current.id && toDate(other.start) < end && start < toDate(other.end)
  )
  if (overlaps) return 'overlap'
  const full = fullWindows.some(
    (window) => toDate(window.start) < end && start < toDate(window.end)
  )
  return full ? 'full' : null
}

interface DroppedChange {
  start: Date
  end: Date
  kind: SchedulerChangeKind
}

interface Notice {
  now: Date
  leadMinutes: number
  /** The first start offered to the user, past the notice. */
  earliest: Date
  current: { start: Date | string }
}

/**
 * Moves a dropped booking, or cuts its stretched start, so that it starts no sooner than the
 * notice allows. It never starts later than it already did: its own start is always allowed.
 */
export function fitToNotice(
  { start, end, kind }: DroppedChange,
  { now, leadMinutes, earliest, current }: Notice
): { start: Date; end: Date; adjusted: boolean } {
  if (kind === 'resize-end' || !isBookingLocked(start, now, leadMinutes)) {
    return { start, end, adjusted: false }
  }
  const floor = new Date(Math.min(earliest.getTime(), toDate(current.start).getTime()))
  const shifted =
    kind === 'move' ? new Date(end.getTime() + floor.getTime() - start.getTime()) : end
  return { start: floor, end: shifted, adjusted: true }
}

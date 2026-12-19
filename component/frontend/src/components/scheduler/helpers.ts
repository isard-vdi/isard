import type { SchedulerEvent, SchedulerRange, SchedulerView } from './types'

export function toDate(value: Date | string): Date {
  return value instanceof Date ? value : new Date(value)
}

export function startOfDay(d: Date): Date {
  const r = new Date(d)
  r.setHours(0, 0, 0, 0)
  return r
}

/** weekStartsOn: 0 = Sunday, 1 = Monday (default). */
export function startOfWeek(d: Date, weekStartsOn: 0 | 1 = 1): Date {
  const r = startOfDay(d)
  const day = r.getDay()
  const diff = (day - weekStartsOn + 7) % 7
  r.setDate(r.getDate() - diff)
  return r
}

export function endOfWeek(d: Date, weekStartsOn: 0 | 1 = 1): Date {
  const start = startOfWeek(d, weekStartsOn)
  const end = addDays(start, 7)
  end.setMilliseconds(-1)
  return end
}

export function startOfMonth(d: Date): Date {
  const r = new Date(d.getFullYear(), d.getMonth(), 1)
  return r
}

export function endOfMonth(d: Date): Date {
  return new Date(d.getFullYear(), d.getMonth() + 1, 0, 23, 59, 59, 999)
}

export function addDays(d: Date, n: number): Date {
  const r = new Date(d)
  r.setDate(r.getDate() + n)
  return r
}

export function addMonths(d: Date, n: number): Date {
  const day = d.getDate()
  const r = new Date(d)
  r.setDate(1)
  r.setMonth(r.getMonth() + n)
  const lastDay = new Date(r.getFullYear(), r.getMonth() + 1, 0).getDate()
  r.setDate(Math.min(day, lastDay))
  return r
}

export function isSameDay(a: Date, b: Date): boolean {
  return (
    a.getFullYear() === b.getFullYear() &&
    a.getMonth() === b.getMonth() &&
    a.getDate() === b.getDate()
  )
}

/** Look of today's label in every view. */
export const TODAY_CLASS = 'rounded-sm bg-brand-700 px-2 font-semibold text-base-white'

export function eachDayOfInterval(start: Date, end: Date): Date[] {
  const out: Date[] = []
  const cursor = startOfDay(start)
  const last = startOfDay(end)
  while (cursor <= last) {
    out.push(new Date(cursor))
    cursor.setDate(cursor.getDate() + 1)
  }
  return out
}

/** Whether the event covers any part of the day; a zero-length event counts on its own day. */
export function overlapsDay(event: SchedulerEvent, day: Date): boolean {
  const start = toDate(event.start)
  const end = toDate(event.end)
  const dayStart = startOfDay(day)
  const dayEnd = addDays(dayStart, 1)
  return start < dayEnd && (end > dayStart || isSameDay(start, day))
}

export interface DaySegment {
  event: SchedulerEvent
  start: Date
  end: Date
}

/** The part of each event that falls inside the day's visible hours. */
export function segmentsForDay(
  events: SchedulerEvent[],
  day: Date,
  hourRange: [number, number]
): DaySegment[] {
  const from = startOfDay(day)
  from.setHours(hourRange[0])
  const to = startOfDay(day)
  to.setHours(hourRange[1])
  return events.flatMap((event) => {
    const start = toDate(event.start)
    const end = toDate(event.end)
    if (start >= to || end < from || (end.getTime() === from.getTime() && end > start)) return []
    return [{ event, start: start < from ? from : start, end: end > to ? to : end }]
  })
}

/** Wall-clock minutes from the first visible hour of `day` to `date`. */
export function minutesFromDayTop(date: Date, day: Date, hourFrom: number): number {
  const dayOffset = Math.round(
    (startOfDay(date).getTime() - startOfDay(day).getTime()) / 86_400_000
  )
  return (dayOffset * 24 + date.getHours() - hourFrom) * 60 + date.getMinutes()
}

export interface PlacedSegment extends DaySegment {
  column: number
  columns: number
}

/** Gives each segment a column inside its cluster of overlaps; background segments go first. */
export function layoutSegments(segments: DaySegment[]): PlacedSegment[] {
  const span = (s: DaySegment) => ({
    start: s.start.getTime(),
    end: Math.max(s.end.getTime(), s.start.getTime() + 1)
  })
  const byStart = [...segments].sort(
    (a, b) => a.start.getTime() - b.start.getTime() || b.end.getTime() - a.end.getTime()
  )
  const clusters: DaySegment[][] = []
  let clusterEnd = -Infinity
  for (const segment of byStart) {
    const { start, end } = span(segment)
    if (start >= clusterEnd) clusters.push([])
    clusters[clusters.length - 1].push(segment)
    clusterEnd = Math.max(clusterEnd, end)
  }
  return clusters.flatMap((cluster) => {
    const ordered = [...cluster].sort(
      (a, b) => Number(!!b.event.background) - Number(!!a.event.background)
    )
    const columns: { start: number; end: number }[][] = []
    const placed = ordered.map((segment) => {
      const own = span(segment)
      let column = columns.findIndex((taken) =>
        taken.every((other) => own.end <= other.start || own.start >= other.end)
      )
      if (column === -1) column = columns.push([]) - 1
      columns[column].push(own)
      return { ...segment, column, columns: 0 }
    })
    placed.forEach((segment) => (segment.columns = columns.length))
    return placed
  })
}

const OVERLAP_SHARE = 1.7
// Leaves room for the hover guide between the background events and the rest.
const FOREGROUND_Z = 10

/** Position of a placed segment in its day column; later columns overlap earlier ones. */
export function segmentStyle(segment: PlacedSegment, day: Date, hourRange: [number, number]) {
  const [hourFrom, hourTo] = hourRange
  const total = (hourTo - hourFrom) * 60
  const top = minutesFromDayTop(segment.start, day, hourFrom)
  const bottom = minutesFromDayTop(segment.end, day, hourFrom)
  const share = 100 / segment.columns
  const left = segment.column * share
  const width =
    segment.column === segment.columns - 1 ? share : Math.min(100 - left, share * OVERLAP_SHARE)
  return {
    top: `${Math.max(0, (top / total) * 100)}%`,
    height: `${Math.max(2, ((bottom - top) / total) * 100)}%`,
    left: `calc(${left}% + 0.25rem)`,
    width: `calc(${width}% - 0.5rem)`,
    zIndex: segment.column + (segment.event.background ? 1 : FOREGROUND_Z)
  }
}

/** Snap minutes to nearest multiple. */
export function snapMinutes(minutes: number, snap: number): number {
  return Math.round(minutes / snap) * snap
}

/**
 * Visible range for a view + anchor.
 * End is exclusive — the start of the next period (midnight).
 */
export function computeRange(
  view: SchedulerView,
  anchor: Date,
  weekStartsOn: 0 | 1 = 1
): SchedulerRange {
  if (view === 'day') {
    const start = startOfDay(anchor)
    return { start, end: addDays(start, 1) }
  }
  if (view === 'week') {
    const start = startOfWeek(anchor, weekStartsOn)
    return { start, end: addDays(start, 7) }
  }
  // month: the six weeks its grid always shows, from the one containing day 1
  const start = startOfWeek(startOfMonth(anchor), weekStartsOn)
  return { start, end: addDays(start, 42) }
}

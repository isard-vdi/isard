import { addDays, startOfDay, startOfWeek, toDate } from '@/components/scheduler/helpers'
import type { TimelineZoom } from './types'

const MINUTE = 60_000
const HOUR = 60 * MINUTE
const DAY = 24 * HOUR

export interface ZoomConfig {
  columnWidth: number
  /** Columns built on each side of the centre of the window. */
  halfWindow: number
  /** Average duration of one column, to turn a drag distance into time. */
  msPerColumn: number
  snapMs: number
}

export const ZOOM_CONFIG: Record<TimelineZoom, ZoomConfig> = {
  hour: { columnWidth: 44, halfWindow: 240, msPerColumn: HOUR, snapMs: 15 * MINUTE },
  day: { columnWidth: 36, halfWindow: 200, msPerColumn: DAY, snapMs: DAY },
  week: { columnWidth: 72, halfWindow: 104, msPerColumn: 7 * DAY, snapMs: DAY },
  month: { columnWidth: 100, halfWindow: 60, msPerColumn: 30.44 * DAY, snapMs: DAY }
}

export const ZOOMS: TimelineZoom[] = ['hour', 'day', 'week', 'month']

export const MIN_ITEM_WIDTH = 6

export function floorUnit(zoom: TimelineZoom, date: Date): Date {
  if (zoom === 'hour') {
    const r = new Date(date)
    r.setMinutes(0, 0, 0)
    return r
  }
  if (zoom === 'day') return startOfDay(date)
  if (zoom === 'week') return startOfWeek(date)
  return new Date(date.getFullYear(), date.getMonth(), 1)
}

export function addUnit(zoom: TimelineZoom, date: Date, n: number): Date {
  if (zoom === 'hour') return new Date(date.getTime() + n * HOUR)
  if (zoom === 'day') return addDays(date, n)
  if (zoom === 'week') return addDays(date, 7 * n)
  return new Date(date.getFullYear(), date.getMonth() + n, 1)
}

/** Start times of the columns around `center`, plus the end of the last one. */
export function buildColumns(zoom: TimelineZoom, center: Date): number[] {
  const { halfWindow } = ZOOM_CONFIG[zoom]
  const first = addUnit(zoom, floorUnit(zoom, center), -halfWindow)
  return Array.from({ length: 2 * halfWindow + 1 }, (_, i) => addUnit(zoom, first, i).getTime())
}

/** Horizontal position of `date`; dates outside the columns are extrapolated. */
export function columnX(columns: number[], width: number, date: Date | string): number {
  const t = toDate(date).getTime()
  const last = columns.length - 1
  if (t <= columns[0]) return ((t - columns[0]) / (columns[1] - columns[0])) * width
  if (t >= columns[last]) {
    return last * width + ((t - columns[last]) / (columns[last] - columns[last - 1])) * width
  }
  let lo = 0
  let hi = last
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1
    if (columns[mid] <= t) lo = mid
    else hi = mid
  }
  return lo * width + ((t - columns[lo]) / (columns[lo + 1] - columns[lo])) * width
}

export function dateAtX(columns: number[], width: number, x: number): Date {
  const i = Math.max(0, Math.min(columns.length - 2, Math.floor(x / width)))
  return new Date(columns[i] + ((x - i * width) / width) * (columns[i + 1] - columns[i]))
}

/** Where picking `date` in the date dropdowns lands: the start of its day, month or year. */
export function periodStart(zoom: TimelineZoom, date: Date): Date {
  if (zoom === 'hour') return startOfDay(date)
  if (zoom === 'day') return new Date(date.getFullYear(), date.getMonth(), 1)
  if (zoom === 'week') return startOfWeek(new Date(date.getFullYear(), date.getMonth(), 1))
  return new Date(date.getFullYear(), 0, 1)
}

export function cellStart(zoom: TimelineZoom, date: Date): Date {
  return zoom === 'hour' ? floorUnit('hour', date) : startOfDay(date)
}

export function snapDate(zoom: TimelineZoom, date: Date): Date {
  if (zoom === 'hour') {
    const step = ZOOM_CONFIG.hour.snapMs
    return new Date(Math.round(date.getTime() / step) * step)
  }
  const day = startOfDay(date)
  return date.getTime() - day.getTime() >= DAY / 2 ? addDays(day, 1) : day
}

/** Moves `date` by whole snap steps, so a whole-day move keeps its time of day. */
export function shiftSnap(zoom: TimelineZoom, date: Date, steps: number): Date {
  return zoom === 'hour'
    ? new Date(date.getTime() + steps * ZOOM_CONFIG.hour.snapMs)
    : addDays(date, steps)
}

export function isoWeek(date: Date): number {
  const thursday = startOfDay(date)
  thursday.setDate(thursday.getDate() + 3 - ((thursday.getDay() + 6) % 7))
  const firstThursday = new Date(thursday.getFullYear(), 0, 4)
  return (
    1 +
    Math.round(
      ((thursday.getTime() - firstThursday.getTime()) / DAY -
        3 +
        ((firstThursday.getDay() + 6) % 7)) /
        7
    )
  )
}

export interface ItemPlacement {
  left: number
  width: number
  clippedStart: boolean
  clippedEnd: boolean
}

export function itemPlacement(
  columns: number[],
  width: number,
  start: Date | string,
  end: Date | string
): ItemPlacement | null {
  const total = (columns.length - 1) * width
  const a = columnX(columns, width, start)
  const b = columnX(columns, width, end)
  if (b <= 0 || a >= total) return null
  const left = Math.max(0, a)
  const right = Math.min(total, b)
  return {
    left,
    width: Math.max(MIN_ITEM_WIDTH, right - left),
    clippedStart: a < 0,
    clippedEnd: b > total
  }
}

export function stackRowItems(items: { id: string; start: Date | string; end: Date | string }[]): {
  lanes: Map<string, number>
  count: number
} {
  const sorted = [...items].sort((a, b) => toDate(a.start).getTime() - toDate(b.start).getTime())
  const laneEnds: number[] = []
  const lanes = new Map<string, number>()
  for (const item of sorted) {
    const start = toDate(item.start).getTime()
    let lane = laneEnds.findIndex((end) => end <= start)
    if (lane === -1) lane = laneEnds.push(0) - 1
    laneEnds[lane] = toDate(item.end).getTime()
    lanes.set(item.id, lane)
  }
  return { lanes, count: Math.max(1, laneEnds.length) }
}

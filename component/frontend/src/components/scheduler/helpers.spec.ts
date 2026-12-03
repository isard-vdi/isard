import { describe, expect, it } from 'vitest'
import {
  addDays,
  addMonths,
  computeRange,
  eachDayOfInterval,
  isSameDay,
  layoutSegments,
  minutesFromDayTop,
  segmentsForDay,
  segmentStyle,
  snapMinutes,
  startOfDay,
  startOfMonth,
  startOfWeek,
  endOfMonth,
  endOfWeek
} from './helpers'
import type { SchedulerEvent } from './types'

describe('startOfDay', () => {
  it('returns midnight of the same day', () => {
    const d = new Date(2026, 5, 8, 14, 37, 22, 500)
    const r = startOfDay(d)
    expect(r.getFullYear()).toBe(2026)
    expect(r.getMonth()).toBe(5)
    expect(r.getDate()).toBe(8)
    expect(r.getHours()).toBe(0)
    expect(r.getMinutes()).toBe(0)
    expect(r.getSeconds()).toBe(0)
    expect(r.getMilliseconds()).toBe(0)
  })
})

describe('startOfWeek', () => {
  it('returns Monday by default (weekStartsOn=1)', () => {
    // 2026-06-08 is a Monday already
    const monday = new Date(2026, 5, 8)
    expect(startOfWeek(monday).getDate()).toBe(8)
    // 2026-06-10 is a Wednesday
    const wed = new Date(2026, 5, 10)
    expect(startOfWeek(wed).getDate()).toBe(8)
    // 2026-06-14 is a Sunday
    const sun = new Date(2026, 5, 14)
    expect(startOfWeek(sun).getDate()).toBe(8)
  })

  it('returns Sunday when weekStartsOn=0', () => {
    const wed = new Date(2026, 5, 10) // Wednesday
    expect(startOfWeek(wed, 0).getDate()).toBe(7) // Sunday June 7
  })
})

describe('endOfWeek', () => {
  it('returns Sunday 23:59:59.999 for default Monday-start week', () => {
    const monday = new Date(2026, 5, 8)
    const end = endOfWeek(monday)
    expect(end.getDate()).toBe(14) // Sunday
    expect(end.getHours()).toBe(23)
    expect(end.getMinutes()).toBe(59)
  })
})

describe('startOfMonth / endOfMonth', () => {
  it('returns first/last day of month', () => {
    const d = new Date(2026, 5, 15)
    expect(startOfMonth(d).getDate()).toBe(1)
    expect(endOfMonth(d).getDate()).toBe(30) // June has 30 days
  })
})

describe('addDays', () => {
  it('handles month boundary', () => {
    const d = new Date(2026, 5, 28) // June 28
    expect(addDays(d, 5).getDate()).toBe(3) // July 3
    expect(addDays(d, 5).getMonth()).toBe(6) // July
  })
  it('handles negative', () => {
    const d = new Date(2026, 5, 2)
    expect(addDays(d, -5).getDate()).toBe(28) // May 28
    expect(addDays(d, -5).getMonth()).toBe(4)
  })
})

describe('addMonths', () => {
  it('clamps day when target month has fewer days', () => {
    const d = new Date(2026, 0, 31) // Jan 31
    const r = addMonths(d, 1)
    expect(r.getMonth()).toBe(1) // February
    expect(r.getDate()).toBe(28) // Feb 28 (2026 is not leap)
  })
})

describe('isSameDay', () => {
  it('ignores time component', () => {
    expect(isSameDay(new Date(2026, 5, 8, 0, 0), new Date(2026, 5, 8, 23, 59))).toBe(true)
    expect(isSameDay(new Date(2026, 5, 8), new Date(2026, 5, 9))).toBe(false)
  })
})

describe('eachDayOfInterval', () => {
  it('returns inclusive list of days', () => {
    const start = new Date(2026, 5, 8) // Monday
    const end = new Date(2026, 5, 14) // Sunday
    const days = eachDayOfInterval(start, end)
    expect(days).toHaveLength(7)
    expect(days[0].getDate()).toBe(8)
    expect(days[6].getDate()).toBe(14)
  })
})

describe('snapMinutes', () => {
  it('snaps to nearest 15 (snap=15)', () => {
    expect(snapMinutes(7, 15)).toBe(0)
    expect(snapMinutes(8, 15)).toBe(15)
    expect(snapMinutes(22, 15)).toBe(15)
    expect(snapMinutes(23, 15)).toBe(30)
  })
  it('snaps to nearest 30', () => {
    expect(snapMinutes(14, 30)).toBe(0)
    expect(snapMinutes(15, 30)).toBe(30)
    expect(snapMinutes(44, 30)).toBe(30)
    expect(snapMinutes(45, 30)).toBe(60)
  })
})

describe('computeRange', () => {
  const anchor = new Date(2026, 5, 10) // Wednesday June 10
  it('day view: midnight to midnight+1', () => {
    const r = computeRange('day', anchor)
    expect(r.start.getDate()).toBe(10)
    expect(r.start.getHours()).toBe(0)
    expect(r.end.getDate()).toBe(11)
    expect(r.end.getHours()).toBe(0)
  })
  it('week view: Monday to exclusive Monday of next week', () => {
    const r = computeRange('week', anchor)
    expect(r.start.getDate()).toBe(8) // Monday June 8
    expect(r.end.getDate()).toBe(15) // Monday June 15 (exclusive)
    expect(r.end.getHours()).toBe(0)
    expect(r.end.getMinutes()).toBe(0)
  })
  it("month view: start of week containing day 1 → exclusive Monday after last day's week", () => {
    const r = computeRange('month', anchor)
    // June 2026: 1 = Mon. So week containing day 1 starts at June 1 (Mon).
    expect(r.start.getMonth()).toBe(5)
    expect(r.start.getDate()).toBe(1)
    // June 30 = Tue. Week containing it starts Mon June 29. End = addDays(June 29, 7) = July 6.
    expect(r.end.getMonth()).toBe(6) // July
    expect(r.end.getDate()).toBe(6)
    expect(r.end.getHours()).toBe(0)
  })
})

const at = (hours: number, minutes = 0, date = 8) => new Date(2026, 5, date, hours, minutes)
const event = (id: string, start: Date, end: Date, background = false): SchedulerEvent => ({
  id,
  start,
  end,
  title: id,
  background
})
const segment = (id: string, start: Date, end: Date, background = false) => ({
  event: event(id, start, end, background),
  start,
  end
})

describe('segmentsForDay', () => {
  const day = new Date(2026, 5, 8)
  const visible = (events: SchedulerEvent[]) =>
    segmentsForDay(events, day, [8, 18]).map((s) => [s.event.id, s.start, s.end])

  it('clips each event to the visible hours of the day', () => {
    expect(
      visible([
        event('early', at(7), at(9)),
        event('late', at(17), at(20)),
        event('in', at(10), at(11))
      ])
    ).toEqual([
      ['early', at(8), at(9)],
      ['late', at(17), at(18)],
      ['in', at(10), at(11)]
    ])
  })

  it('shows the part of a multi-day event that falls on the day', () => {
    expect(visible([event('overnight', at(22, 0, 7), at(10))])).toEqual([
      ['overnight', at(8), at(10)]
    ])
  })

  it('leaves out events outside the visible hours, or ending where they start', () => {
    expect(
      visible([
        event('evening', at(19), at(20)),
        event('before', at(6), at(8)),
        event('tomorrow', at(9, 0, 9), at(10, 0, 9))
      ])
    ).toEqual([])
  })

  it('keeps a zero-length event at the first visible hour', () => {
    expect(visible([event('instant', at(8), at(8))])).toEqual([['instant', at(8), at(8)]])
  })
})

describe('layoutSegments', () => {
  const placement = (segments: ReturnType<typeof segment>[]) =>
    Object.fromEntries(layoutSegments(segments).map((s) => [s.event.id, [s.column, s.columns]]))

  it('gives events that do not overlap the whole width', () => {
    expect(placement([segment('a', at(9), at(10)), segment('b', at(10), at(11))])).toEqual({
      a: [0, 1],
      b: [0, 1]
    })
  })

  it('puts overlapping events in columns of their own', () => {
    expect(placement([segment('a', at(9), at(11)), segment('b', at(10), at(12))])).toEqual({
      a: [0, 2],
      b: [1, 2]
    })
  })

  it('reuses a column once the event in it has ended', () => {
    expect(
      placement([
        segment('long', at(9), at(13)),
        segment('a', at(9), at(10)),
        segment('b', at(11), at(12))
      ])
    ).toEqual({ long: [0, 2], a: [1, 2], b: [1, 2] })
  })

  it('puts a background event in the first column, even when a booking starts earlier', () => {
    expect(
      placement([segment('booking', at(8), at(9)), segment('window', at(8, 30), at(12), true)])
    ).toEqual({ window: [0, 2], booking: [1, 2] })
  })
})

describe('segmentStyle', () => {
  const day = new Date(2026, 5, 8)

  it('places a segment by its hours and widens the earlier column under the later one', () => {
    const [first, last] = layoutSegments([
      segment('a', at(9), at(12)),
      segment('b', at(10), at(12))
    ])
    expect(segmentStyle(first, day, [0, 24])).toEqual({
      top: '37.5%',
      height: '12.5%',
      left: 'calc(0% + 0.25rem)',
      width: 'calc(85% - 0.5rem)',
      zIndex: 1
    })
    expect(segmentStyle(last, day, [0, 24])).toMatchObject({
      left: 'calc(50% + 0.25rem)',
      width: 'calc(50% - 0.5rem)',
      zIndex: 2
    })
  })
})

describe('minutesFromDayTop', () => {
  it('counts minutes from the first visible hour', () => {
    expect(minutesFromDayTop(at(9, 30), new Date(2026, 5, 8), 8)).toBe(90)
  })

  it('keeps counting past midnight', () => {
    expect(minutesFromDayTop(at(1, 0, 9), new Date(2026, 5, 8), 8)).toBe(1020)
  })
})

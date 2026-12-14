import { describe, it, expect } from 'vitest'
import {
  availabilityWindows,
  overridableWindows,
  toSchedulerEvents,
  unavailableEvents,
  type ApiBookingInput,
  type BookingSchedulerEvent
} from './adapter'

describe('toSchedulerEvents (API -> SchedulerEvent)', () => {
  const items = [
    {
      id: 'bk1',
      start: '2025-06-15T10:00:00+0000',
      end: '2025-06-15T11:00:00+0000',
      event_type: 'event',
      title: 'mine',
      user_id: 'u1',
      units: 1
    },
    {
      start: '2025-06-15T08:00:00Z',
      end: '2025-06-15T20:00:00Z',
      event_type: 'available',
      units: 8
    },
    {
      start: '2025-06-15T12:00:00Z',
      end: '2025-06-15T13:00:00Z',
      event_type: 'overridable',
      units: 1
    },
    {
      start: '2025-06-15T14:00:00Z',
      end: '2025-06-15T15:00:00Z',
      event_type: 'unavailable',
      units: 0
    }
  ] as unknown as ApiBookingInput[]

  it('keeps bookings with their title and the default variant', () => {
    const [bk] = toSchedulerEvents(items)
    expect(bk).toMatchObject({ id: 'bk1', title: 'mine', variant: 'default' })
    expect(bk.start).toBeInstanceOf(Date)
  })

  it("keeps the booking's owner and never gives one to a window", () => {
    const [bk, avail] = toSchedulerEvents(items)
    expect(bk.userId).toBe('u1')
    expect(avail.userId).toBeUndefined()
  })

  it('gives availability and overridable windows distinct variants', () => {
    const [, avail, over] = toSchedulerEvents(items)
    expect(avail.variant).toBe('success')
    expect(over.variant).toBe('warning')
  })

  it('lists only the overridable windows', () => {
    const windows = overridableWindows(toSchedulerEvents(items))
    expect(windows).toEqual([
      { start: new Date('2025-06-15T12:00:00Z'), end: new Date('2025-06-15T13:00:00Z') }
    ])
  })

  it('washes availability lightly so that the bookings stand out', () => {
    const [, avail, over] = toSchedulerEvents(items)
    expect(avail.class).toContain('bg-success-50')
    expect(over.class).toContain('bg-warning-50')
    expect(String(avail.class)).not.toContain('bg-success-800')
  })

  it('tags each event with its layer and draws only availability behind', () => {
    const [bk, avail, over] = toSchedulerEvents(items)
    expect(bk).toMatchObject({ layer: 'bookings', background: false })
    expect(avail).toMatchObject({ layer: 'availability', background: true })
    expect(over).toMatchObject({ layer: 'availability', background: true })
  })

  it("reads apiv4's '+0000' offsets as well as 'Z'", () => {
    const [bk, avail] = toSchedulerEvents(items)
    expect((bk.start as Date).toISOString()).toBe('2025-06-15T10:00:00.000Z')
    expect((avail.end as Date).toISOString()).toBe('2025-06-15T20:00:00.000Z')
  })

  it('names the availability windows', () => {
    const [, avail, over] = toSchedulerEvents(items)
    expect(avail.title).toBe('Available')
    expect(over.title).toBe('Overridable')
  })

  it('keeps unavailable intervals as full cards that are not bookable windows', () => {
    const events = toSchedulerEvents(items)
    expect(events).toHaveLength(4)
    expect(events[3]).toMatchObject({
      title: 'Fully booked',
      variant: 'destructive',
      background: true,
      layer: 'availability',
      full: true
    })
    expect(String(events[3].class)).toContain('cursor-not-allowed')
    expect(String(events[3].class)).not.toContain('sr-only')
  })

  it('returns an empty array for no input', () => {
    expect(toSchedulerEvents(undefined)).toEqual([])
  })
})

describe('unavailableEvents (gaps no availability window covers)', () => {
  const at = (hours: number, date = 15) => new Date(2026, 5, date, hours)
  const range = { start: at(0), end: at(0, 16) }
  const windowOf = (
    id: string,
    start: Date,
    end: Date,
    layer: BookingSchedulerEvent['layer'] = 'availability'
  ): BookingSchedulerEvent => ({ id, title: id, start, end, layer, background: true })
  const gaps = (events: BookingSchedulerEvent[]) =>
    unavailableEvents(range, events).map((gap) => [gap.start, gap.end])

  it('covers the whole range when there is no availability', () => {
    expect(gaps([])).toEqual([[at(0), at(0, 16)]])
  })

  it('fills before, between and after the windows', () => {
    expect(gaps([windowOf('evening', at(18), at(20)), windowOf('morning', at(8), at(12))])).toEqual(
      [
        [at(0), at(8)],
        [at(12), at(18)],
        [at(20), at(0, 16)]
      ]
    )
  })

  it('merges windows that overlap or touch', () => {
    expect(
      gaps([
        windowOf('a', at(8), at(11)),
        windowOf('b', at(10), at(12)),
        windowOf('c', at(12), at(14))
      ])
    ).toEqual([
      [at(0), at(8)],
      [at(14), at(0, 16)]
    ])
  })

  it('clips windows that start before or end after the range, and ignores those outside it', () => {
    expect(
      gaps([
        windowOf('yesterday', at(9, 14), at(10, 14)),
        windowOf('overnight', at(20, 14), at(6)),
        windowOf('into tomorrow', at(22), at(4, 16)),
        windowOf('tomorrow', at(9, 16), at(10, 16))
      ])
    ).toEqual([[at(6), at(22)]])
  })

  it('leaves no gap when a window covers the whole range', () => {
    expect(gaps([windowOf('all day', at(0), at(0, 16))])).toEqual([])
  })

  it('does not count bookings as availability', () => {
    expect(gaps([windowOf('booking', at(8), at(12), 'bookings')])).toEqual([[at(0), at(0, 16)]])
  })

  it('hatches each gap, hides its text from sight and blocks the cursor', () => {
    const [gap] = unavailableEvents(range, [windowOf('morning', at(8), at(12))])
    const classes = String(gap.class)
    expect(classes).toContain('cursor-not-allowed')
    expect(classes).toContain('pointer-events-auto')
    expect(classes).toContain('repeating-linear-gradient')
    expect(classes).toContain('[&>*]:sr-only')
  })

  it('draws each gap as a background card on the availability layer', () => {
    const [gap] = unavailableEvents(range, [windowOf('morning', at(8), at(12))])
    expect(gap).toMatchObject({
      id: `unavailable-${at(0).toISOString()}`,
      title: 'No plan',
      variant: 'destructive',
      background: true,
      layer: 'availability'
    })
  })
})

describe('unavailableEvents with full slots', () => {
  const at = (hours: number) => new Date(2026, 5, 15, hours)
  const range = { start: at(0), end: at(24) }

  it('does not draw a no-plan gap over a full slot', () => {
    const full = toSchedulerEvents([
      { start: at(8).toISOString(), end: at(12).toISOString(), event_type: 'unavailable', units: 0 }
    ] as unknown as ApiBookingInput[])
    expect(unavailableEvents(range, full).map((gap) => [gap.start, gap.end])).toEqual([
      [at(0), at(8)],
      [at(12), at(24)]
    ])
  })

  it('drops events of zero length', () => {
    const empty = toSchedulerEvents([
      { start: at(12).toISOString(), end: at(12).toISOString(), event_type: 'available', units: 1 }
    ] as unknown as ApiBookingInput[])
    expect(empty).toEqual([])
  })

  it('does not offer a full slot as a bookable window', () => {
    const full = toSchedulerEvents([
      { start: at(8).toISOString(), end: at(12).toISOString(), event_type: 'unavailable', units: 0 }
    ] as unknown as ApiBookingInput[])
    expect(availabilityWindows(full, range)).toEqual([])
  })
})

describe('availabilityWindows (plan windows on the dates shown)', () => {
  const at = (hours: number, date = 15) => new Date(2026, 5, date, hours)
  const week = { start: at(0), end: at(0, 22) }
  const event = (
    id: string,
    start: Date,
    end: Date,
    layer: BookingSchedulerEvent['layer'] = 'availability'
  ): BookingSchedulerEvent => ({ id, title: id, start, end, layer, background: true })
  const hours = (windows: { start: Date; end: Date }[]) =>
    windows.map((w) => [w.start.getHours(), w.end.getHours()])

  it('lists the availability windows in time order and leaves out the bookings', () => {
    const windows = availabilityWindows(
      [
        event('late', at(16), at(18)),
        event('mine', at(11), at(12), 'bookings'),
        event('early', at(10), at(14))
      ],
      week
    )
    expect(hours(windows)).toEqual([
      [10, 14],
      [16, 18]
    ])
  })

  it('leaves out the windows outside the dates shown', () => {
    const windows = availabilityWindows(
      [
        event('in', at(10), at(12)),
        event('far', new Date(2400, 11, 22, 21), new Date(2400, 11, 22, 22))
      ],
      week
    )
    expect(hours(windows)).toEqual([[10, 12]])
  })
})

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { bookingEventSchema } from './schema'

const valid = {
  title: '',
  startDate: '2026-06-15',
  startTime: '10:00',
  endDate: '2026-06-15',
  endTime: '11:00'
}

const codes = (value: typeof valid) => {
  const result = bookingEventSchema.safeParse(value)
  return result.success ? [] : result.error.issues.map((issue) => issue.message)
}

describe('bookingEventSchema', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-06-15T08:00:00'))
  })
  afterEach(() => vi.useRealTimers())

  it('accepts a future range', () => {
    expect(codes(valid)).toEqual([])
  })

  it.each([
    ['an end before the start', { endTime: '09:00' }, 'end-before-start'],
    ['an end equal to the start', { endTime: '10:00' }, 'end-before-start'],
    ['an end on an earlier day', { endDate: '2026-06-14', endTime: '12:00' }, 'end-before-start'],
    ['less than five minutes', { endTime: '10:04' }, 'minimum-time'],
    ['a start in the past', { startTime: '07:00' }, 'past-booking'],
    ['a missing time', { startTime: '' }, 'required'],
    ['a title over 80 characters', { title: 'x'.repeat(81) }, 'max-length']
  ])('rejects %s', (_case, change, code) => {
    expect(codes({ ...valid, ...change })).toContain(code)
  })
})

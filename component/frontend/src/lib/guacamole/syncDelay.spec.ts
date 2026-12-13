import { describe, expect, it, vi } from 'vitest'
import { createSyncDelay, summarize } from './syncDelay'

describe('createSyncDelay', () => {
  it('measures the delay above the lowest clock offset seen', () => {
    const onSync = createSyncDelay(vi.fn())

    expect(onSync(1000, 6000)).toBe(0)
    expect(onSync(2000, 7150)).toBe(150)
    expect(onSync(3000, 7900)).toBe(0)
    expect(onSync(4000, 9000)).toBe(100)
  })

  it('ignores a timestamp that is not a number', () => {
    const report = vi.fn()
    const onSync = createSyncDelay(report, 10)

    expect(onSync(Number('abc'), 1000)).toBeNull()
    expect(onSync(100, 1000)).toBe(0)
    expect(report).not.toHaveBeenCalled()
  })

  it('reports a summary once per window and starts a new one', () => {
    const report = vi.fn()
    const onSync = createSyncDelay(report, 1000)

    onSync(0, 100)
    onSync(100, 400)
    expect(report).not.toHaveBeenCalled()

    onSync(200, 1100)
    expect(report).toHaveBeenCalledTimes(1)
    expect(report).toHaveBeenLastCalledWith({
      samples: 3,
      delay_min_ms: 0,
      delay_median_ms: 200,
      delay_max_ms: 800
    })

    onSync(300, 1500)
    onSync(400, 2100)
    expect(report).toHaveBeenCalledTimes(2)
    expect(report).toHaveBeenLastCalledWith({
      samples: 2,
      delay_min_ms: 1100,
      delay_median_ms: 1350,
      delay_max_ms: 1600
    })
  })
})

describe('summarize', () => {
  it('takes the middle value of an odd count', () => {
    expect(summarize([30, 10, 20])).toEqual({
      samples: 3,
      delay_min_ms: 10,
      delay_median_ms: 20,
      delay_max_ms: 30
    })
  })

  it('averages the two middle values of an even count', () => {
    expect(summarize([40, 10, 30, 20])).toEqual({
      samples: 4,
      delay_min_ms: 10,
      delay_median_ms: 25,
      delay_max_ms: 40
    })
  })
})

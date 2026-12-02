import { describe, expect, it } from 'vitest'

import {
  isRunning,
  runningCount,
  visibilityKey,
  visibilityStateFromCounts,
  type MatrixDesktop
} from './deployment-visibility'

const desktop = (status: string | null): MatrixDesktop => ({
  desktop_id: `desktop-${status}`,
  visible: true,
  status
})

describe('isRunning', () => {
  it('counts every status the API would stop', () => {
    expect(isRunning(desktop('Started'))).toBe(true)
    expect(isRunning(desktop('Starting'))).toBe(true)
    expect(isRunning(desktop('StartingPaused'))).toBe(true)
    expect(isRunning(desktop('Shutting-down'))).toBe(true)
  })

  it('leaves out the ones hiding cannot interrupt', () => {
    expect(isRunning(desktop('Stopped'))).toBe(false)
    expect(isRunning(desktop('Failed'))).toBe(false)
    expect(isRunning(desktop(null))).toBe(false)
    expect(isRunning(undefined)).toBe(false)
  })
})

describe('runningCount', () => {
  it('is what the confirmation offers to stop', () => {
    expect(runningCount([desktop('Started'), desktop('Stopped'), desktop('Starting')])).toBe(2)
    expect(runningCount([])).toBe(0)
  })
})

describe('visibilityKey', () => {
  it('names the three states the list badge and filter share', () => {
    expect(visibilityKey(visibilityStateFromCounts(20, 20, true))).toBe('visible')
    expect(visibilityKey(visibilityStateFromCounts(9, 15, true))).toBe('partial')
    expect(visibilityKey(visibilityStateFromCounts(0, 24, false))).toBe('hidden')
  })

  it('falls back to the flag for a deployment with no desktops', () => {
    expect(visibilityKey(visibilityStateFromCounts(0, 0, true))).toBe('visible')
    expect(visibilityKey(visibilityStateFromCounts(0, 0, false))).toBe('hidden')
  })
})

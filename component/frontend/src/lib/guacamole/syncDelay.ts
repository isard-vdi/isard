export interface SyncDelaySummary {
  samples: number
  delay_min_ms: number
  delay_median_ms: number
  delay_max_ms: number
}

// The sync timestamp is the guacd wall clock, so only the delay above the lowest offset seen is meaningful.
export function createSyncDelay(
  report: (summary: SyncDelaySummary) => void,
  windowMs = 30000
): (serverTs: number, now?: number) => number | null {
  let minOffset = Infinity
  let samples: number[] = []
  let windowStart: number | null = null

  return (serverTs, now = Date.now()) => {
    const offset = now - Number(serverTs)
    if (!Number.isFinite(offset)) return null

    if (offset < minOffset) minOffset = offset
    const delay = offset - minOffset
    samples.push(delay)

    if (windowStart === null) windowStart = now
    if (now - windowStart >= windowMs) {
      report(summarize(samples))
      samples = []
      windowStart = now
    }

    return delay
  }
}

export function summarize(samples: number[]): SyncDelaySummary {
  const sorted = [...samples].sort((a, b) => a - b)
  const at = (i: number) => sorted[i] ?? 0
  const n = sorted.length
  const median = n % 2 ? at((n - 1) / 2) : (at(n / 2 - 1) + at(n / 2)) / 2

  return {
    samples: n,
    delay_min_ms: at(0),
    delay_median_ms: median,
    delay_max_ms: at(n - 1)
  }
}

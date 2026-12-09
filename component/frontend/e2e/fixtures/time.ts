const HOUR = 3_600_000

/**
 * Wednesday 06:00 UTC of next week. The browser clock is set to it, so the week view shows days
 * that are all in the server's future (plans and bookings cannot start in the past) and the dates
 * do not depend on the day the suite runs.
 */
export function anchor(now = new Date()): Date {
  const date = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), 6))
  const toWednesday = (3 - date.getUTCDay() + 7) % 7
  return new Date(date.getTime() + (toWednesday + 7) * 24 * HOUR)
}

/**
 * The first full hour at least an hour from now. Plans just before it look started or finished to
 * a browser pinned to it, yet are in the server's future; it stays within the session token.
 */
export function planningNow(now = new Date()): Date {
  return new Date(Math.ceil((now.getTime() + HOUR) / HOUR) * HOUR)
}

/** `hours` hours after the anchor's 00:00 UTC of day `day` (0 is the anchor's Wednesday). */
export function at(base: Date, day: number, hour: number): Date {
  const midnight = Date.UTC(base.getUTCFullYear(), base.getUTCMonth(), base.getUTCDate())
  return new Date(midnight + day * 24 * HOUR + hour * HOUR)
}

/** How the scheduler prints a range: UTC, 12-hour clock, en-US (the tests pin both). */
export function range(start: Date, end: Date): string {
  const format = new Intl.DateTimeFormat('en-US', {
    hour: '2-digit',
    minute: '2-digit',
    timeZone: 'UTC'
  })
  return `${format.format(start)} – ${format.format(end)}`
}

/** The window the API reports for a plan: the planner ends it one minute before the plan's end. */
export function windowRange(start: Date, end: Date): string {
  return range(start, new Date(end.getTime() - 60_000))
}

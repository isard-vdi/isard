const HOUR = 60
const DAY = 24 * HOUR

// A rule has no "unlimited" value: admins type a huge number instead (999999). From these values on
// the limit can't be reached in practice, so it counts as no limit.
const UNREACHABLE_MINUTES = 365 * DAY
const UNREACHABLE_ITEMS = 9999

type DurationUnit = 'days' | 'hours' | 'minutes'

/** Splits minutes into its non-zero units, largest first; 0 is "0 minutes". */
export function durationParts(minutes: number): { unit: DurationUnit; count: number }[] {
  const parts: { unit: DurationUnit; count: number }[] = [
    { unit: 'days', count: Math.floor(minutes / DAY) },
    { unit: 'hours', count: Math.floor((minutes % DAY) / HOUR) },
    { unit: 'minutes', count: minutes % HOUR }
  ]
  const shown = parts.filter((part) => part.count > 0)
  return shown.length ? shown : [{ unit: 'minutes', count: 0 }]
}

/** A duration in words, such as "1 h 30 min"; `t` is the caller's, so that it follows its language. */
export const formatDuration = (
  minutes: number,
  t: (key: string, named: Record<string, unknown>, plural: number) => string
) =>
  durationParts(minutes)
    .map(({ unit, count }) => t(`components.bookings.item.status-bar.${unit}`, { count }, count))
    .join(' ')

export const isUnlimitedTime = (maxTime: number) => maxTime >= UNREACHABLE_MINUTES
export const isUnlimitedItems = (maxItems: number) => maxItems >= UNREACHABLE_ITEMS

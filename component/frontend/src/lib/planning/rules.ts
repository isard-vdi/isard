import type { Plan } from './adapter'

export const MINIMUM_PLAN_MINUTES = 5

export type PlanRuleError = 'past-start' | 'end-before-start' | 'too-short' | 'overlap'

interface PlanChange {
  start: Date
  end: Date
  now: Date
  /** The other plans of the same card. */
  plans: Plan[]
}

export function validatePlanChange({ start, end, now, plans }: PlanChange): PlanRuleError | null {
  if (start < now) return 'past-start'
  if (end <= start) return 'end-before-start'
  if (end.getTime() - start.getTime() < MINIMUM_PLAN_MINUTES * 60_000) return 'too-short'
  const overlaps = plans.some((other) => other.start < end && start < other.end)
  return overlaps ? 'overlap' : null
}

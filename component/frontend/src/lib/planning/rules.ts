import { planState, type Plan } from './adapter'

export const MINIMUM_PLAN_MINUTES = 5

export type PlanRuleError =
  | 'finished'
  | 'started'
  | 'past-start'
  | 'end-before-start'
  | 'too-short'
  | 'overlap'

interface PlanChange {
  start: Date
  end: Date
  now: Date
  /** The other plans of the same card. */
  plans: Plan[]
  /** The plan being changed; absent when creating one. */
  current?: Plan
}

export function validatePlanChange({
  start,
  end,
  now,
  plans,
  current
}: PlanChange): PlanRuleError | null {
  const startChanged = !current || start.getTime() !== current.start.getTime()
  if (current) {
    const state = planState(current, now)
    if (state === 'finished') return 'finished'
    if (state === 'running' && startChanged) return 'started'
  }
  if (startChanged && start < now) return 'past-start'
  if (end <= start) return 'end-before-start'
  if (end.getTime() - start.getTime() < MINIMUM_PLAN_MINUTES * 60_000) return 'too-short'
  const overlaps = plans.some(
    (other) => other.id !== current?.id && other.start < end && start < other.end
  )
  return overlaps ? 'overlap' : null
}

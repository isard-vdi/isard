import type { PlanningItem, ReservableItemResponse } from '@/gen/oas/apiv4'
import type { TimelineEdge, TimelineItem, TimelineRow } from '@/components/timeline'
import { formatAsDate, formatAsTime, parseApiDate } from '@/lib/booking/date-utils'
import type { PlanningCardOption, PlanningDraft } from './schema'

export type GpuCard = ReservableItemResponse

export type PlanState = 'finished' | 'running' | 'upcoming'

export interface Plan {
  id: string
  cardId: string
  profile: string
  units: number | null
  start: Date
  end: Date
}

const ROUND_MS = 5 * 60_000

/** The planner stores ends one second before a five-minute mark; show them on the mark. */
function displayEnd(end: Date): Date {
  return end.getSeconds() === 59 ? new Date(end.getTime() + 1000) : end
}

export function toPlan(item: PlanningItem): Plan {
  return {
    id: item.id,
    cardId: item.item_id,
    profile: item.subitem_id,
    units: item.units ?? null,
    start: parseApiDate(item.start),
    end: displayEnd(parseApiDate(item.end))
  }
}

/** The window the planner stores for a requested one, which decides the bookings it keeps. */
export function toServerWindow(start: Date, end: Date): { start: Date; end: Date } {
  const ceil = (date: Date) => Math.ceil(date.getTime() / ROUND_MS) * ROUND_MS
  return { start: new Date(ceil(start)), end: new Date(ceil(end) - 1000) }
}

export function planState(plan: Plan, now: Date): PlanState {
  if (plan.end <= now) return 'finished'
  if (plan.start <= now) return 'running'
  return 'upcoming'
}

export function toTimelineRows(cards: GpuCard[], showCategory: boolean): TimelineRow[] {
  return cards.map((card) => ({
    id: card.id,
    label: card.name,
    description: [
      [card.brand, card.model].filter(Boolean).join(' '),
      showCategory ? card.category_name : null
    ]
      .filter(Boolean)
      .join(' · ')
  }))
}

export function toTimelineItems(
  plans: Plan[],
  now: Date,
  unitsLabel: (units: number) => string
): TimelineItem[] {
  const editableEdges: Record<PlanState, TimelineEdge[]> = {
    upcoming: ['start', 'end'],
    running: ['end'],
    finished: []
  }
  return plans.map((plan) => {
    const state = planState(plan, now)
    return {
      id: plan.id,
      rowId: plan.cardId,
      start: plan.start,
      end: plan.end,
      title: plan.profile,
      description: plan.units != null ? unitsLabel(plan.units) : undefined,
      variant: state === 'finished' ? 'muted' : 'default',
      movable: state === 'upcoming',
      resizable: editableEdges[state]
    }
  })
}

export function toCardOptions(cards: GpuCard[]): PlanningCardOption[] {
  return cards.map((card) => ({ id: card.id, name: card.name, profiles: card.profiles_enabled }))
}

export function toDraft(
  cardId: string,
  subitemId: string,
  start?: Date,
  end?: Date
): PlanningDraft {
  return {
    cardId,
    subitemId,
    startDate: start ? formatAsDate(start) : '',
    startTime: start ? formatAsTime(start) : '',
    endDate: end ? formatAsDate(end) : '',
    endTime: end ? formatAsTime(end) : ''
  }
}

/** A booking held by a plan, as the plan bookings endpoint returns it. */
export interface RawPlanBooking {
  id: string
  username?: string
  category?: string
  title?: string
  units?: number | null
  start: string
  end: string
}

export interface PlanBooking {
  id: string
  user: string
  category: string
  title: string
  units: number | null
  start: Date
  end: Date
}

export function toPlanBooking(raw: RawPlanBooking): PlanBooking {
  return {
    id: raw.id,
    user: raw.username ?? '',
    category: raw.category ?? '',
    title: raw.title ?? '',
    units: raw.units ?? null,
    start: parseApiDate(raw.start),
    end: parseApiDate(raw.end)
  }
}

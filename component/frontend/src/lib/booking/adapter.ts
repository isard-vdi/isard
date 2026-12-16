import { cva } from 'class-variance-authority'
import type {
  AvailabilityResponse,
  BookingEventResponse,
  UserBookingResponse
} from '@/gen/oas/apiv4'
import type { SchedulerEvent, SchedulerEventVariant, SchedulerFade } from '@/components/scheduler'
import { toDate } from '@/components/scheduler/helpers'
import { i18n } from '@/lib/i18n'
import { parseApiDate } from './date-utils'

export type ApiBookingInput = UserBookingResponse | BookingEventResponse | AvailabilityResponse

interface ApiBookingShape {
  id?: string
  item_id?: string
  item_type?: string
  title?: string
  start: string
  end: string
  event_type?: string
  user_id?: string
}

const t = i18n.global.t

function getItemTitle(eventType: string | undefined): string {
  switch (eventType) {
    case 'available':
      return t('components.bookings.item.event-titles.available')
    case 'unavailable':
      return t('components.bookings.item.event-titles.full')
    case 'overridable':
      return t('components.bookings.item.event-titles.overridable')
    default:
      return ''
  }
}

export type BookingLayer = 'availability' | 'bookings'

// The full and no-plan cards take the pointer on purpose: they show the blocked cursor.
const windowVariants = cva('', {
  variants: {
    window: {
      available: 'bg-success-50 hover:bg-success-50 border-l-4 border-success-600 text-success-900',
      overridable:
        'bg-warning-50 hover:bg-warning-50 border-l-4 border-warning-600 text-warning-900',
      full: [
        'bg-error-50 hover:bg-error-50 border-l-4 border-error-600 text-error-900',
        'bg-[repeating-linear-gradient(135deg,transparent_0_6px,var(--error-200)_6px_7px)]',
        'pointer-events-auto cursor-not-allowed'
      ],
      noPlan: [
        'bg-gray-warm-100 hover:bg-gray-warm-100 text-gray-warm-500',
        'bg-[repeating-linear-gradient(135deg,transparent_0_6px,var(--gray-warm-300)_6px_7px)]',
        'pointer-events-auto cursor-not-allowed [&>*]:sr-only'
      ]
    }
  }
})

// The text gets the pale tone of the stripes: the full one would make a short card look bookable.
const WINDOW_FADE = {
  available: {
    class:
      'bg-base-white/50 bg-[repeating-linear-gradient(135deg,transparent_0_6px,var(--success-300)_6px_7px)]',
    textClass: 'bg-[color-mix(in_srgb,var(--success-50),var(--base-white))]',
    wholeClass: 'border-success-300'
  },
  overridable: {
    class:
      'bg-base-white/50 bg-[repeating-linear-gradient(135deg,transparent_0_6px,var(--warning-300)_6px_7px)]',
    textClass: 'bg-[color-mix(in_srgb,var(--warning-50),var(--base-white))]',
    wholeClass: 'border-warning-300'
  }
}

/** Stripes the part of a plan window before `from`, the first time that can be booked. */
export function fadeWindow(event: BookingSchedulerEvent, from: Date): BookingSchedulerEvent {
  if (event.layer !== 'availability' || event.full || toDate(event.start) >= from) return event
  const fade: SchedulerFade = {
    until: from,
    ...WINDOW_FADE[event.overridable ? 'overridable' : 'available']
  }
  return { ...event, fade }
}

const AVAILABILITY_VARIANT: Record<string, SchedulerEventVariant> = {
  available: 'success',
  overridable: 'warning'
}

export type BookingSchedulerEvent = SchedulerEvent & {
  layer: BookingLayer
  full?: boolean
  overridable?: boolean
  itemId?: string
  itemType?: string
  userId?: string
}

export function toSchedulerEvent(input: ApiBookingInput): BookingSchedulerEvent | null {
  const item = input as ApiBookingShape
  const eventType = item.event_type ?? 'event'
  const id = item.id ?? `${eventType}-${item.start}`
  const base = {
    id,
    start: parseApiDate(item.start),
    end: parseApiDate(item.end),
    itemId: item.item_id,
    itemType: item.item_type
  }
  if (eventType === 'unavailable') {
    return {
      ...base,
      title: getItemTitle(eventType),
      variant: 'destructive',
      class: windowVariants({ window: 'full' }),
      background: true,
      layer: 'availability',
      full: true
    }
  }
  if (eventType !== 'event') {
    return {
      ...base,
      title: getItemTitle(eventType),
      variant: AVAILABILITY_VARIANT[eventType] ?? 'success',
      class: windowVariants({ window: eventType === 'overridable' ? 'overridable' : 'available' }),
      background: true,
      layer: 'availability',
      overridable: eventType === 'overridable'
    }
  }
  return {
    ...base,
    title: item.title ?? '',
    variant: 'default',
    background: false,
    layer: 'bookings',
    userId: item.user_id
  }
}

export function toSchedulerEvents(items: ApiBookingInput[] | undefined): BookingSchedulerEvent[] {
  return (items ?? [])
    .map(toSchedulerEvent)
    .filter((event): event is BookingSchedulerEvent => event !== null)
    .filter((event) => toDate(event.end) > toDate(event.start))
}

export function availabilityWindows(
  events: BookingSchedulerEvent[],
  range: { start: Date; end: Date }
): { start: Date; end: Date }[] {
  return events
    .filter((event) => event.layer === 'availability' && !event.full)
    .map((event) => ({ start: toDate(event.start), end: toDate(event.end) }))
    .filter((window) => window.start < range.end && window.end > range.start)
    .sort((a, b) => a.start.getTime() - b.start.getTime())
}

export function overridableWindows(events: BookingSchedulerEvent[]): { start: Date; end: Date }[] {
  return events
    .filter((event) => event.overridable)
    .map((event) => ({ start: toDate(event.start), end: toDate(event.end) }))
}

/** Cards for every part of `range` that neither a plan window nor a full slot covers. */
export function unavailableEvents(
  range: { start: Date; end: Date },
  events: BookingSchedulerEvent[]
): BookingSchedulerEvent[] {
  const windows = events
    .filter((event) => event.layer === 'availability')
    .map((event) => ({ start: toDate(event.start), end: toDate(event.end) }))
    .sort((a, b) => a.start.getTime() - b.start.getTime())
  const gaps: { start: Date; end: Date }[] = []
  let cursor = range.start
  for (const window of windows) {
    if (window.end <= cursor) continue
    if (window.start >= range.end) break
    if (window.start > cursor) gaps.push({ start: cursor, end: window.start })
    cursor = window.end
    if (cursor >= range.end) break
  }
  if (cursor < range.end) gaps.push({ start: cursor, end: range.end })
  return gaps.map((gap) => ({
    id: `unavailable-${gap.start.toISOString()}`,
    title: t('components.bookings.item.event-titles.no-plan'),
    start: gap.start,
    end: gap.end,
    variant: 'destructive',
    class: windowVariants({ window: 'noPlan' }),
    background: true,
    layer: 'availability'
  }))
}

export interface BookingPriority {
  forbidTime: number
  maxTime: number
  maxItems: number
}

export function parsePriority(raw: {
  forbid_time?: number
  max_time?: number | null
  max_items?: number | null
}): BookingPriority {
  return {
    forbidTime: raw.forbid_time ?? 0,
    maxTime: raw.max_time ?? 0,
    maxItems: raw.max_items ?? 0
  }
}

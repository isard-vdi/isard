import type {
  AvailabilityResponse,
  BookingEventResponse,
  UserBookingResponse
} from '@/gen/oas/apiv4'
import type { SchedulerEvent, SchedulerEventVariant } from '@/components/scheduler'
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
}

const t = i18n.global.t

function getItemTitle(eventType: string | undefined): string {
  switch (eventType) {
    case 'available':
      return t('components.bookings.item.event-titles.available')
    case 'unavailable':
      return t('components.bookings.item.event-titles.unavailable')
    case 'overridable':
      return t('components.bookings.item.event-titles.overridable')
    default:
      return ''
  }
}

export type BookingLayer = 'availability' | 'bookings'

const AVAILABILITY_VARIANT: Record<string, SchedulerEventVariant> = {
  available: 'success',
  overridable: 'warning'
}

export type BookingSchedulerEvent = SchedulerEvent & {
  layer: BookingLayer
  itemId?: string
  itemType?: string
}

export function toSchedulerEvent(input: ApiBookingInput): BookingSchedulerEvent | null {
  const item = input as ApiBookingShape
  const eventType = item.event_type ?? 'event'
  if (eventType === 'unavailable') return null
  const id = item.id ?? `${eventType}-${item.start}`
  const base = {
    id,
    start: parseApiDate(item.start),
    end: parseApiDate(item.end),
    itemId: item.item_id,
    itemType: item.item_type
  }
  if (eventType !== 'event') {
    return {
      ...base,
      title: getItemTitle(eventType),
      variant: AVAILABILITY_VARIANT[eventType] ?? 'success',
      background: true,
      layer: 'availability'
    }
  }
  return {
    ...base,
    title: item.title ?? '',
    variant: 'default',
    background: false,
    layer: 'bookings'
  }
}

export function toSchedulerEvents(items: ApiBookingInput[] | undefined): BookingSchedulerEvent[] {
  return (items ?? [])
    .map(toSchedulerEvent)
    .filter((event): event is BookingSchedulerEvent => event !== null)
}

export function availabilityWindows(
  events: BookingSchedulerEvent[],
  range: { start: Date; end: Date }
): { start: Date; end: Date }[] {
  return events
    .filter((event) => event.layer === 'availability')
    .map((event) => ({ start: toDate(event.start), end: toDate(event.end) }))
    .filter((window) => window.start < range.end && window.end > range.start)
    .sort((a, b) => a.start.getTime() - b.start.getTime())
}

/** Red cards for every part of `range` that no availability window covers. */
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
    title: getItemTitle('unavailable'),
    start: gap.start,
    end: gap.end,
    variant: 'destructive',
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

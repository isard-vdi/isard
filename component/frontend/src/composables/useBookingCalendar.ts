import { computed, toValue, type MaybeRefOrGetter } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import {
  getBookingDesktopOptions,
  getBookingDeploymentOptions,
  getUserDesktopsOptions
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'
import { toSchedulerEvents, type BookingSchedulerEvent } from '@/lib/booking/adapter'
import type { BookingItemType, BookingReturnType } from '@/lib/booking/constants'
import { resolveDesktopKind, type DesktopKind } from '@/lib/desktops'
import { domainKindStyle } from '@/lib/domainKind'
import { cn } from '@/lib/utils'

export interface DateRange {
  start: string
  end: string
}

function useBookingKindAccent(itemType: MaybeRefOrGetter<BookingItemType>) {
  const desktops = useQuery(
    computed(() => ({ ...getUserDesktopsOptions(), enabled: toValue(itemType) === 'desktop' }))
  )
  const kinds = computed(
    () =>
      new Map(
        (desktops.data.value?.desktops ?? []).map((desktop) => [
          desktop.id,
          resolveDesktopKind(desktop)
        ])
      )
  )
  const kindOf = (event: BookingSchedulerEvent): DesktopKind =>
    event.itemType === 'deployment'
      ? 'deployment'
      : (kinds.value.get(event.itemId ?? '') ?? 'persistent')
  return (events: BookingSchedulerEvent[]): BookingSchedulerEvent[] =>
    events.map((event) =>
      event.layer === 'bookings'
        ? { ...event, class: cn(event.class, domainKindStyle(kindOf(event)).accent) }
        : event
    )
}

export function useItemBookings(
  itemType: MaybeRefOrGetter<BookingItemType>,
  itemId: MaybeRefOrGetter<string>,
  range: MaybeRefOrGetter<DateRange>,
  returnType: MaybeRefOrGetter<BookingReturnType> = () => 'all'
) {
  const query = useQuery(
    computed(() => {
      const id = toValue(itemId)
      const r = toValue(range)
      const ret = toValue(returnType)
      const opts = {
        path: { item_id: id },
        query: { startDate: r.start, endDate: r.end, returnType: ret, returnUnavailable: true }
      }
      const base =
        toValue(itemType) === 'desktop'
          ? getBookingDesktopOptions(opts)
          : getBookingDeploymentOptions(opts)
      return { ...base, refetchOnWindowFocus: 'always' as const, retry: false }
    })
  )
  const withKindAccent = useBookingKindAccent(itemType)
  const events = computed(() => withKindAccent(toSchedulerEvents(query.data.value ?? [])))
  return { ...query, events }
}

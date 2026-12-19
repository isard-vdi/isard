import { computed, toValue, type MaybeRefOrGetter } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import {
  getBookingDesktopOptions,
  getBookingDeploymentOptions
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'
import { toSchedulerEvents } from '@/lib/booking/adapter'
import { bookingItemColor } from '@/lib/booking/item-color'
import type { BookingItemType } from '@/lib/booking/constants'

export interface DateRange {
  start: string
  end: string
}

export function useItemBookings(
  itemType: MaybeRefOrGetter<BookingItemType>,
  itemId: MaybeRefOrGetter<string>,
  range: MaybeRefOrGetter<DateRange>
) {
  const query = useQuery(
    computed(() => {
      const id = toValue(itemId)
      const r = toValue(range)
      const opts = {
        path: { item_id: id },
        query: {
          startDate: r.start,
          endDate: r.end,
          returnType: 'all' as const,
          returnUnavailable: true
        }
      }
      const base =
        toValue(itemType) === 'desktop'
          ? getBookingDesktopOptions(opts)
          : getBookingDeploymentOptions(opts)
      return { ...base, refetchOnWindowFocus: 'always' as const, retry: false }
    })
  )
  const events = computed(() =>
    toSchedulerEvents(query.data.value ?? []).map((event) =>
      event.layer === 'bookings'
        ? { ...event, class: bookingItemColor(toValue(itemId)).card }
        : event
    )
  )
  return { ...query, events }
}

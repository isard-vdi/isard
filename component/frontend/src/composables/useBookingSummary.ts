import { computed, toValue, type MaybeRefOrGetter } from 'vue'
import { keepPreviousData, useQuery } from '@tanstack/vue-query'
import {
  getAllDeploymentsOptions,
  getUserBookingsOptions,
  getUserDesktopsOptions
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'
import { toSchedulerEvents, type BookingSchedulerEvent } from '@/lib/booking/adapter'
import { bookingItemColor, type BookingItemColor } from '@/lib/booking/item-color'
import { BOOKING_EDIT_ICON, type BookingItemType } from '@/lib/booking/constants'
import type { Role } from '@/lib/auth'
import { useAuthStore } from '@/stores/auth'
import type { DateRange } from './useBookingCalendar'

export interface SummaryEvent extends BookingSchedulerEvent {
  itemName: string
  bookingTitle: string
  // Whether the user may open the item's bookings and delete this one. A member of a deployment
  // sees its bookings in the summary but is not its owner or co-owner.
  manageable: boolean
}

export interface SummaryItem {
  id: string
  type: BookingItemType
  name: string
  color: BookingItemColor
}

const DEPLOYMENT_ROLES: Role[] = ['admin', 'manager', 'advanced']

export function useBookingSummary(range: MaybeRefOrGetter<DateRange>) {
  const query = useQuery(
    computed(() => {
      const { start, end } = toValue(range)
      return {
        ...getUserBookingsOptions({ query: { startDate: start, endDate: end } }),
        refetchOnWindowFocus: 'always' as const,
        placeholderData: keepPreviousData,
        retry: false
      }
    })
  )
  const desktops = useQuery(getUserDesktopsOptions())
  const authStore = useAuthStore()
  const canSeeDeployments = computed(() =>
    DEPLOYMENT_ROLES.includes(authStore.user?.role_id as Role)
  )
  const deployments = useQuery(
    computed(() => ({ ...getAllDeploymentsOptions(), enabled: canSeeDeployments.value }))
  )

  const names = computed(() => {
    const map = new Map<string, string>()
    for (const desktop of desktops.data.value?.desktops ?? []) map.set(desktop.id, desktop.name)
    for (const deployment of deployments.data.value?.deployments ?? []) {
      map.set(deployment.id, deployment.name)
    }
    return map
  })

  const manageableDeployments = computed(() => {
    const role = authStore.user?.role_id
    if (role === 'admin' || role === 'manager') return null
    return new Set((deployments.data.value?.deployments ?? []).map((deployment) => deployment.id))
  })

  const events = computed<SummaryEvent[]>(() =>
    toSchedulerEvents(query.data.value ?? [])
      .filter((event) => event.layer === 'bookings' && event.itemId)
      .map((event) => {
        const itemName = names.value.get(event.itemId!) ?? event.title
        const manageable =
          event.itemType !== 'deployment' ||
          manageableDeployments.value === null ||
          manageableDeployments.value.has(event.itemId!)
        return {
          ...event,
          itemName,
          bookingTitle: event.title,
          manageable,
          hoverIcon: manageable ? BOOKING_EDIT_ICON : undefined,
          title: itemName,
          class: bookingItemColor(event.itemId!).card
        }
      })
  )

  const items = computed<SummaryItem[]>(() => {
    const seen = new Map<string, SummaryItem>()
    for (const event of events.value) {
      if (seen.has(event.itemId!)) continue
      seen.set(event.itemId!, {
        id: event.itemId!,
        type: event.itemType === 'deployment' ? 'deployment' : 'desktop',
        name: event.itemName,
        color: bookingItemColor(event.itemId!)
      })
    }
    return [...seen.values()].sort((a, b) => a.name.localeCompare(b.name))
  })

  return { ...query, events, items }
}

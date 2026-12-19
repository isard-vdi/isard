import { computed, toValue, type MaybeRefOrGetter } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import {
  getBookingPriorityDeploymentOptions,
  getBookingPriorityDesktopOptions
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'
import { parsePriority } from '@/lib/booking/adapter'
import type { BookingItemType } from '@/lib/booking/constants'

export function useBookingPriority(
  itemType: MaybeRefOrGetter<BookingItemType>,
  itemId: MaybeRefOrGetter<string | null>
) {
  const query = useQuery(
    computed(() => {
      const opts = { path: { item_id: toValue(itemId) ?? '' } }
      const base =
        toValue(itemType) === 'deployment'
          ? getBookingPriorityDeploymentOptions(opts)
          : getBookingPriorityDesktopOptions(opts)
      return { ...base, enabled: Boolean(toValue(itemId)), retry: false }
    })
  )

  const priority = computed(() => {
    const raw = query.data.value
    return raw
      ? parsePriority(raw as { forbid_time?: number; max_time?: number; max_items?: number })
      : { forbidTime: 0, maxTime: 0, maxItems: 0 }
  })

  const itemName = computed(() => (query.data.value as { name?: string } | undefined)?.name ?? '')

  // The priority is given per GPU profile the item reserves, so its keys are those profiles.
  const gpuProfiles = computed(() =>
    Object.keys(
      (query.data.value as { priority?: Record<string, number> } | undefined)?.priority ?? {}
    )
  )

  return { ...query, priority, itemName, gpuProfiles }
}

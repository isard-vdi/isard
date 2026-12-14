import { computed, toValue, type MaybeRefOrGetter } from 'vue'
import { keepPreviousData, useQueries, useQuery } from '@tanstack/vue-query'

import {
  getItemPlanningsOptions,
  getReservableItemsOptions
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'
import type { TimelineRange } from '@/components/timeline'
import { toPlan, type GpuCard, type Plan } from '@/lib/planning/adapter'

export function useReservableGpus() {
  const query = useQuery({
    ...getReservableItemsOptions({ path: { reservable_type: 'gpus' } }),
    retry: false
  })
  const cards = computed<GpuCard[]>(() => query.data.value?.items ?? [])
  return { ...query, cards }
}

export function useCardPlans(
  cards: MaybeRefOrGetter<GpuCard[]>,
  range: MaybeRefOrGetter<TimelineRange | null>
) {
  const results = useQueries({
    queries: computed(() => {
      const window = toValue(range)
      if (!window) return []
      return toValue(cards).map((card) => ({
        ...getItemPlanningsOptions({
          path: { reservable_item_id: card.id },
          query: { start: window.start.toISOString(), end: window.end.toISOString() }
        }),
        placeholderData: keepPreviousData,
        refetchOnWindowFocus: 'always' as const,
        retry: false
      }))
    })
  })

  const plans = computed<Plan[]>(() =>
    results.value.flatMap((result) => (result.data?.plannings ?? []).map(toPlan))
  )
  const isError = computed(
    () => results.value.length > 0 && results.value.every((result) => result.isError)
  )
  const refetch = () => results.value.forEach((result) => void result.refetch())

  return { plans, isError, refetch }
}

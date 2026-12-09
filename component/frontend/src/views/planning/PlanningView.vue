<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useNow } from '@vueuse/core'

import { EmptyState, PageContainer } from '@/components/page'
import PlanningTimeline from '@/components/planning/PlanningTimeline.vue'
import type { TimelineRange, TimelineZoom } from '@/components/timeline'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { toTimelineItems, toTimelineRows } from '@/lib/planning/adapter'
import { useCardPlans, useReservableGpus } from '@/composables/usePlanningData'
import { useAuthStore } from '@/stores/auth'

const MINUTE = 60_000

const { t } = useI18n()
const authStore = useAuthStore()
const isAdmin = computed(() => authStore.user?.role_id === 'admin')

const zoom = ref<TimelineZoom>('day')
const range = ref<TimelineRange | null>(null)
const now = useNow({ interval: MINUTE })

const {
  cards,
  isPending: cardsPending,
  isError: cardsError,
  error: cardsFailure,
  refetch: refetchCards
} = useReservableGpus()
const { plans, isError: plansError, refetch: refetchPlans } = useCardPlans(cards, range)

const forbidden = computed(
  () => (cardsFailure.value as { error?: string } | null)?.error === 'forbidden'
)

const rows = computed(() => toTimelineRows(cards.value, isAdmin.value))
const items = computed(() =>
  toTimelineItems(plans.value, now.value, (units) => t('components.planning.units', units))
)
</script>

<template>
  <PageContainer>
    <EmptyState
      v-if="forbidden"
      data-slot="planning-forbidden"
      :title="t('components.planning.forbidden.title')"
      :description="t('components.planning.forbidden.description')"
    />
    <div
      v-else-if="cardsPending"
      data-slot="planning-loading"
      class="flex flex-col gap-4 rounded-lg border border-gray-warm-300 bg-base-white px-8 py-4"
    >
      <Skeleton class="h-9 w-2/3" />
      <Skeleton class="h-96 w-full" />
    </div>
    <div
      v-else-if="cardsError"
      data-slot="planning-load-error"
      class="flex items-center gap-3 rounded-lg border border-gray-warm-300 bg-base-white px-8 py-4 text-error-700"
    >
      <span>{{ t('api.loading-error') }}</span>
      <Button hierarchy="secondary-gray" size="sm" @click="refetchCards()">
        {{ t('components.calendar.retry') }}
      </Button>
    </div>
    <EmptyState v-else-if="cards.length === 0" data-slot="planning-no-cards" kind="gpu-cards" />
    <div
      v-else
      class="flex flex-col gap-2 rounded-lg border border-gray-warm-300 bg-base-white px-8 py-4"
    >
      <div
        v-if="plansError"
        data-slot="planning-plans-error"
        class="flex items-center gap-3 py-2 text-error-700"
      >
        <span>{{ t('api.loading-error') }}</span>
        <Button hierarchy="secondary-gray" size="sm" @click="refetchPlans()">
          {{ t('components.calendar.retry') }}
        </Button>
      </div>
      <PlanningTimeline
        v-model:zoom="zoom"
        :rows="rows"
        :items="items"
        readonly
        @range-change="(value) => (range = value)"
      />
    </div>
  </PageContainer>
</template>

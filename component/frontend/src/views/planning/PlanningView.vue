<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useNow } from '@vueuse/core'

import { EmptyState, PageContainer } from '@/components/page'
import PlanningEventModal from '@/components/planning/PlanningEventModal.vue'
import PlanningTimeline from '@/components/planning/PlanningTimeline.vue'
import { addDays } from '@/components/scheduler/helpers'
import type { TimelineCreatePayload, TimelineRange, TimelineZoom } from '@/components/timeline'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { toast } from '@/components/ui/toast'
import { describeApiError } from '@/lib/api-errors'
import { toCardOptions, toDraft, toTimelineItems, toTimelineRows } from '@/lib/planning/adapter'
import { validatePlanChange, type PlanRuleError } from '@/lib/planning/rules'
import { emptyPlanningDraft, toLocalDate, type PlanningDraft } from '@/lib/planning/schema'
import { useCardPlans, useReservableGpus } from '@/composables/usePlanningData'
import { usePlanningMutations } from '@/composables/usePlanningMutations'
import { useAuthStore } from '@/stores/auth'

const MINUTE = 60_000
const HOUR = 60 * MINUTE

const i18n = useI18n()
const { t } = i18n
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
const { createPlan } = usePlanningMutations()

const forbidden = computed(
  () => (cardsFailure.value as { error?: string } | null)?.error === 'forbidden'
)

const rows = computed(() => toTimelineRows(cards.value, isAdmin.value))
const items = computed(() =>
  toTimelineItems(plans.value, now.value, (units) => t('components.planning.units', units))
)
const cardOptions = computed(() => toCardOptions(cards.value))

const plansOn = (cardId: string) => plans.value.filter((plan) => plan.cardId === cardId)
const ruleError = (code: PlanRuleError) => t(`components.planning.errors.${code}`)
const apiError = (err: unknown) => describeApiError(err, i18n, 'planning')

const modal = reactive({
  open: false,
  draft: emptyPlanningDraft(),
  movedToNow: false,
  error: ''
})

const onlyProfile = (cardId: string) => {
  const profiles = cards.value.find((card) => card.id === cardId)?.profiles_enabled ?? []
  return profiles.length === 1 ? profiles[0] : ''
}

const nextSlot = () => {
  const step = 5 * MINUTE
  return new Date(Math.ceil((Date.now() + MINUTE) / step) * step)
}

function openCreate(cardId: string, start: Date, end: Date) {
  const movedToNow = start < new Date()
  if (movedToNow) {
    const length = Math.max(end.getTime() - start.getTime(), HOUR)
    start = nextSlot()
    end = new Date(start.getTime() + length)
  }
  Object.assign(modal, {
    open: true,
    draft: toDraft(cardId, onlyProfile(cardId), start, end),
    movedToNow,
    error: ''
  })
}

function onCellClick({ rowId, date }: { rowId: string; date: Date }) {
  const end = zoom.value === 'hour' ? new Date(date.getTime() + HOUR) : addDays(date, 1)
  openCreate(rowId, date, end)
}

function onDragCreate({ rowId, start, end }: TimelineCreatePayload) {
  openCreate(rowId, start, end)
}

function onNewPlan() {
  const start = nextSlot()
  openCreate('', start, new Date(start.getTime() + HOUR))
}

function onSubmit(draft: PlanningDraft) {
  modal.error = ''
  const start = toLocalDate(draft.startDate, draft.startTime)
  const end = toLocalDate(draft.endDate, draft.endTime)
  const reason = validatePlanChange({ start, end, now: new Date(), plans: plansOn(draft.cardId) })
  if (reason) {
    modal.error = ruleError(reason)
    return
  }
  createPlan.mutate(
    {
      body: {
        item_type: 'gpus',
        item_id: draft.cardId,
        subitem_id: draft.subitemId,
        start: start.toISOString(),
        end: end.toISOString()
      }
    },
    {
      onSuccess: () => {
        modal.open = false
        toast.success(t('components.planning.toasts.created'))
      },
      onError: (err) => {
        modal.error = apiError(err)
      }
    }
  )
}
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
        @range-change="(value) => (range = value)"
        @cell-click="onCellClick"
        @drag-create="onDragCreate"
      >
        <template #actions>
          <Button icon="plus" size="sm" class="h-9" @click="onNewPlan">
            {{ t('components.planning.new') }}
          </Button>
        </template>
      </PlanningTimeline>
    </div>
    <PlanningEventModal
      :open="modal.open"
      :draft="modal.draft"
      :cards="cardOptions"
      :moved-to-now="modal.movedToNow"
      :submitting="createPlan.isPending.value"
      :api-error="modal.error"
      @close="modal.open = false"
      @submit="onSubmit"
    />
  </PageContainer>
</template>

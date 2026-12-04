<script setup lang="ts">
import { computed, reactive, ref, shallowRef } from 'vue'
import { useI18n } from 'vue-i18n'
import { useNow } from '@vueuse/core'
import { useQueryClient } from '@tanstack/vue-query'

import { EmptyState, PageContainer } from '@/components/page'
import PlanningEventModal from '@/components/planning/PlanningEventModal.vue'
import PlanningTimeline from '@/components/planning/PlanningTimeline.vue'
import { addDays } from '@/components/scheduler/helpers'
import type {
  TimelineCreatePayload,
  TimelineItem,
  TimelineItemChange,
  TimelineRange,
  TimelineZoom
} from '@/components/timeline'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { toast } from '@/components/ui/toast'
import { getPlanBookingsOptions } from '@/gen/oas/apiv4/@tanstack/vue-query.gen'
import { describeApiError } from '@/lib/api-errors'
import { formatAsDate, formatAsTime } from '@/lib/booking/date-utils'
import {
  planState,
  toCardOptions,
  toDraft,
  toPlanBooking,
  toServerWindow,
  toTimelineItems,
  toTimelineRows,
  type Plan,
  type PlanBooking,
  type RawPlanBooking
} from '@/lib/planning/adapter'
import { validatePlanChange, type PlanRuleError } from '@/lib/planning/rules'
import {
  emptyPlanningDraft,
  toLocalDate,
  type PlanningConfirmStep,
  type PlanningDraft,
  type PlanningModalMode
} from '@/lib/planning/schema'
import { useCardPlans, useReservableGpus } from '@/composables/usePlanningData'
import { usePlanningMutations } from '@/composables/usePlanningMutations'
import { useAuthStore } from '@/stores/auth'

const MINUTE = 60_000
const HOUR = 60 * MINUTE

const i18n = useI18n()
const { t } = i18n
const authStore = useAuthStore()
const isAdmin = computed(() => authStore.user?.role_id === 'admin')
const queryClient = useQueryClient()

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
const { createPlan, updatePlan, deletePlan } = usePlanningMutations()

const forbidden = computed(
  () => (cardsFailure.value as { error?: string } | null)?.error === 'forbidden'
)

const pending = ref<{ planId: string; start: Date; end: Date } | null>(null)
const shownPlans = computed(() =>
  plans.value.map((plan) =>
    pending.value?.planId === plan.id
      ? { ...plan, start: pending.value.start, end: pending.value.end }
      : plan
  )
)

const rows = computed(() => toTimelineRows(cards.value, isAdmin.value))
const items = computed(() =>
  toTimelineItems(shownPlans.value, now.value, (units) => t('components.planning.units', units))
)
const cardOptions = computed(() => toCardOptions(cards.value))

const planById = (id: string) => plans.value.find((plan) => plan.id === id)
const plansOn = (cardId: string) => plans.value.filter((plan) => plan.cardId === cardId)
const ruleError = (code: PlanRuleError) => t(`components.planning.errors.${code}`)
const apiError = (err: unknown) => describeApiError(err, i18n, 'planning')

async function planBookings(planId: string): Promise<PlanBooking[] | null> {
  if (!isAdmin.value) return null
  try {
    const bookings = await queryClient.fetchQuery({
      ...getPlanBookingsOptions({ path: { plan_id: planId } }),
      staleTime: 0
    })
    return (bookings as unknown as RawPlanBooking[]).map(toPlanBooking)
  } catch {
    return null
  }
}

async function requestChange(
  plan: Plan,
  start: Date,
  end: Date,
  report: (message: string) => void,
  open?: () => void
) {
  const reason = validatePlanChange({
    start,
    end,
    now: new Date(),
    plans: plansOn(plan.cardId),
    current: plan
  })
  if (reason) return report(ruleError(reason))
  if (start.getTime() === plan.start.getTime() && end.getTime() === plan.end.getTime()) {
    modal.open = false
    return
  }
  open?.()
  pending.value = { planId: plan.id, start, end }
  const bookings = await planBookings(plan.id)
  if (!modal.open || modal.planId !== plan.id) return
  modal.bookings = bookings
  const kept = toServerWindow(start, end)
  const outside =
    bookings?.filter((booking) => booking.start < kept.start || booking.end > kept.end) ?? null
  const lost = outside?.length ?? null

  const update = () =>
    updatePlan.mutate(
      { path: { plan_id: plan.id, start: start.toISOString(), end: end.toISOString() } },
      {
        onSuccess: () => {
          toast.success(
            lost
              ? t('components.planning.toasts.updated-cancelled', lost)
              : t('components.planning.toasts.updated')
          )
          modal.open = false
        },
        onError: (err) => {
          modal.error = apiError(err)
        },
        onSettled: () => {
          pending.value = null
        }
      }
    )

  const formatDate = new Intl.DateTimeFormat(i18n.locale.value, {
    dateStyle: 'medium',
    timeStyle: 'short'
  }).format
  let bookingsLine = t('components.planning.confirm.change-unknown')
  if (lost === 0) bookingsLine = t('components.planning.confirm.change-none')
  else if (lost !== null) bookingsLine = t('components.planning.confirm.change-count', lost)
  showStep(
    {
      title: t('components.planning.confirm.change-title'),
      description: t('components.planning.confirm.change-dates', {
        start: formatDate(start),
        end: formatDate(end)
      }),
      alert: { variant: lost === 0 ? 'warning' : 'destructive', text: bookingsLine },
      bookings: outside ?? [],
      action: t('components.planning.confirm.change'),
      danger: lost !== 0
    },
    update
  )
}

const modal = reactive({
  open: false,
  mode: 'create' as PlanningModalMode,
  planId: '',
  draft: emptyPlanningDraft(),
  startLocked: false,
  readonly: false,
  movedToNow: false,
  bookings: null as PlanBooking[] | null,
  step: null as PlanningConfirmStep | null,
  error: ''
})

const stepAction = shallowRef<(() => void) | null>(null)

function showStep(step: PlanningConfirmStep, action: () => void) {
  modal.error = ''
  modal.step = step
  stepAction.value = action
}

function onBack() {
  modal.step = null
  modal.error = ''
  stepAction.value = null
  pending.value = null
}

function closeModal() {
  modal.open = false
  pending.value = null
}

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
    mode: 'create',
    planId: '',
    draft: toDraft(cardId, onlyProfile(cardId), start, end),
    startLocked: false,
    readonly: false,
    movedToNow,
    bookings: null,
    step: null,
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

function onItemChange({ item, start, end }: TimelineItemChange) {
  const plan = planById(item.id)
  if (!plan) return
  void requestChange(
    plan,
    start,
    end,
    (message) => toast.warning(message),
    () => openPlan(plan, start, end)
  )
}

function onNewPlan() {
  const start = nextSlot()
  openCreate('', start, new Date(start.getTime() + HOUR))
}

function openPlan(plan: Plan, start = plan.start, end = plan.end) {
  const state = planState(plan, new Date())
  Object.assign(modal, {
    open: true,
    mode: 'edit',
    planId: plan.id,
    draft: toDraft(plan.cardId, plan.profile, start, end),
    startLocked: state === 'running',
    readonly: state === 'finished',
    movedToNow: false,
    bookings: null,
    step: null,
    error: ''
  })
}

async function onItemClick({ item }: { item: TimelineItem }) {
  const plan = planById(item.id)
  if (!plan) return
  openPlan(plan)
  const bookings = await planBookings(plan.id)
  if (modal.planId === plan.id) modal.bookings = bookings
}

const draftDate = (date: string, time: string, unchanged: Date) =>
  date === formatAsDate(unchanged) && time === formatAsTime(unchanged)
    ? unchanged
    : toLocalDate(date, time)

function onSubmit(draft: PlanningDraft) {
  modal.error = ''
  if (modal.mode === 'edit') {
    const plan = planById(modal.planId)
    if (!plan) return
    void requestChange(
      plan,
      draftDate(draft.startDate, draft.startTime, plan.start),
      draftDate(draft.endDate, draft.endTime, plan.end),
      (message) => {
        modal.error = message
      }
    )
    return
  }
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

function onDelete() {
  const plan = planById(modal.planId)
  if (!plan) return
  const bookings = modal.bookings
  let text = t('components.planning.confirm.delete-unknown')
  if (bookings?.length === 0) text = t('components.planning.confirm.delete-none')
  else if (bookings) text = t('components.planning.confirm.delete-count', bookings.length)
  showStep(
    {
      title: t('components.planning.confirm.delete-title'),
      alert: { variant: bookings?.length === 0 ? 'warning' : 'destructive', text },
      bookings: bookings ?? [],
      action: t('components.planning.confirm.delete'),
      danger: true
    },
    () =>
      deletePlan.mutate(
        { path: { plan_id: plan.id } },
        {
          onSuccess: () => {
            modal.open = false
            toast.success(t('components.planning.toasts.deleted'))
          },
          onError: (err) => {
            modal.error = apiError(err)
          }
        }
      )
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
        @item-click="onItemClick"
        @cell-click="onCellClick"
        @drag-create="onDragCreate"
        @item-change="onItemChange"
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
      :mode="modal.mode"
      :draft="modal.draft"
      :cards="cardOptions"
      :start-locked="modal.startLocked"
      :readonly="modal.readonly"
      :moved-to-now="modal.movedToNow"
      :bookings-count="modal.bookings?.length ?? null"
      :step="modal.step"
      :submitting="createPlan.isPending.value || updatePlan.isPending.value"
      :deleting="deletePlan.isPending.value"
      :api-error="modal.error"
      @close="closeModal"
      @submit="onSubmit"
      @delete="onDelete"
      @confirm="stepAction?.()"
      @back="onBack"
    />
  </PageContainer>
</template>

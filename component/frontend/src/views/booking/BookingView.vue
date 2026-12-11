<script setup lang="ts">
import { computed, reactive, ref, shallowRef } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import { useNow } from '@vueuse/core'
import { useQuery } from '@tanstack/vue-query'

import BookingEventModal from '@/components/booking/BookingEventModal.vue'
import BookingScheduler from '@/components/booking/BookingScheduler.vue'
import BookingStatusBar, { type NextBooking } from '@/components/booking/BookingStatusBar.vue'
import { EmptyState, PageContainer } from '@/components/page'
import {
  computeRange,
  toDate,
  type SchedulerCreatePayload,
  type SchedulerEvent,
  type SchedulerEventChange,
  type SchedulerView
} from '@/components/scheduler'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { toast } from '@/components/ui/toast'
import {
  getAllDeploymentsOptions,
  getUserDesktopsOptions
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'
import {
  availabilityWindows,
  overridableWindows,
  unavailableEvents,
  type BookingLayer,
  type BookingSchedulerEvent
} from '@/lib/booking/adapter'
import { describeApiError } from '@/lib/api-errors'
import type { BookingItemType, BookingReturnType } from '@/lib/booking/constants'
import { formatAsDate, formatAsTime } from '@/lib/booking/date-utils'
import { bookingItemColor } from '@/lib/booking/item-color'
import { bookingLoadError } from '@/lib/booking/load-error'
import {
  fitToNotice,
  isBookingLocked,
  validateBookingChange,
  type BookingRuleError
} from '@/lib/booking/rules'
import { toLocalDate, type BookingConfirmStep, type BookingEventDraft } from '@/lib/booking/schema'
import { useItemBookings } from '@/composables/useBookingCalendar'
import { useBookingMutations } from '@/composables/useBookingMutations'
import { useBookingPriority } from '@/composables/useBookingPriority'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const authStore = useAuthStore()
const i18n = useI18n()
const { t } = i18n

const itemType = computed<BookingItemType>(() =>
  route.params.type === 'deployment' ? 'deployment' : 'desktop'
)
const itemId = computed(() => String(route.params.id ?? ''))

const view = ref<SchedulerView>('week')
const anchor = ref(new Date())
const visibleRange = computed(() => computeRange(view.value, anchor.value))
const range = computed(() => ({
  start: visibleRange.value.start.toISOString(),
  end: visibleRange.value.end.toISOString()
}))
const returnType = computed<BookingReturnType>(() => (view.value === 'month' ? 'event' : 'all'))

const {
  events,
  isSuccess,
  isError,
  error: eventsError,
  refetch
} = useItemBookings(itemType, itemId, range, returnType)
const {
  priority,
  itemName,
  isPending: priorityPending,
  isError: priorityError,
  error: priorityFailure,
  refetch: refetchPriority
} = useBookingPriority(itemType, itemId)

const errorCode = (error: unknown) =>
  (error as { description_code?: string } | null | undefined)?.description_code
const noGpuProfile = computed(() =>
  [eventsError.value, priorityFailure.value].some((error) => errorCode(error) === 'no_reservables')
)
const loadError = computed(() => !noGpuProfile.value && (isError.value || priorityError.value))
const loadErrorMessage = computed(() =>
  bookingLoadError([priorityFailure.value, eventsError.value], i18n)
)
const retry = () => {
  void refetch()
  void refetchPriority()
}

const desktops = useQuery(
  computed(() => ({ ...getUserDesktopsOptions(), enabled: itemType.value === 'desktop' }))
)
const deployments = useQuery(
  computed(() => ({ ...getAllDeploymentsOptions(), enabled: itemType.value === 'deployment' }))
)
const nextBooking = computed<NextBooking | null>(() => {
  const item =
    itemType.value === 'desktop'
      ? desktops.data.value?.desktops?.find((desktop) => desktop.id === itemId.value)
      : deployments.data.value?.deployments?.find((deployment) => deployment.id === itemId.value)
  if (!item) return null
  return {
    needsBooking: item.needs_booking === true,
    start: item.next_booking_start,
    end: item.next_booking_end
  }
})

const layers = reactive<Record<BookingLayer, boolean>>({ availability: true, bookings: true })
const toggleLayer = (layer: BookingLayer) => {
  layers[layer] = !layers[layer]
}

const showsAvailability = computed(() => returnType.value === 'all' && isSuccess.value)
const windows = computed(() =>
  showsAvailability.value ? availabilityWindows(events.value, visibleRange.value) : []
)
const overridable = computed(() =>
  showsAvailability.value ? overridableWindows(events.value) : []
)
const nothingBookable = computed(() => showsAvailability.value && windows.value.length === 0)
const allBooked = computed(() => nothingBookable.value && events.value.some((event) => event.full))

const unavailable = computed<BookingSchedulerEvent[]>(() =>
  showsAvailability.value ? unavailableEvents(visibleRange.value, events.value) : []
)

const LEAD_MINUTES = 5
const SNAP_MINUTES = 15
const DEFAULT_MINUTES = 60

const now = useNow({ interval: 60_000 })
const leadMinutes = () => Math.max(LEAD_MINUTES, priority.value.forbidTime)

// Whoever sees a deployment's bookings owns or co-owns it, and may change or delete any of them.
const canManage = (booking: BookingSchedulerEvent) => {
  const role = authStore.user?.role_id
  return (
    itemType.value === 'deployment' ||
    role === 'admin' ||
    role === 'manager' ||
    booking.userId === authStore.user?.user_id
  )
}

const editable = (booking: BookingSchedulerEvent, at: Date) =>
  booking.layer === 'bookings' &&
  canManage(booking) &&
  !isBookingLocked(toDate(booking.start), at, leadMinutes())

const pending = ref<{ bookingId: string; start: Date; end: Date } | null>(null)

const visibleEvents = computed<BookingSchedulerEvent[]>(() =>
  [...events.value, ...unavailable.value]
    .filter((event) => layers[event.layer])
    .map((event): BookingSchedulerEvent => {
      if (!editable(event, now.value)) return event
      const moved = pending.value?.bookingId === event.id ? pending.value : null
      return {
        ...event,
        ...(moved && { start: moved.start, end: moved.end }),
        movable: true,
        resizable: ['start', 'end']
      }
    })
)

const { createEvent, updateEvent, deleteEvent } = useBookingMutations()

const modalOpen = ref(false)
const apiError = ref('')
const notice = ref('')
const draft = ref<BookingEventDraft>({
  title: '',
  startDate: '',
  startTime: '',
  endDate: '',
  endTime: ''
})

// The server refuses a start up to the rule's advance time from now (the limit itself included),
// so the first quarter hour offered is strictly after it.
const earliestStart = () => {
  const lead = Math.max(LEAD_MINUTES, priority.value.forbidTime)
  const date = new Date(Date.now() + lead * 60_000)
  const snap = SNAP_MINUTES * 60_000
  const rounded = Math.ceil(date.getTime() / snap) * snap
  return new Date(
    rounded === date.getTime() && lead === priority.value.forbidTime ? rounded + snap : rounded
  )
}

const defaultEnd = (start: Date) => {
  const minutes = priority.value.maxTime > 0 ? priority.value.maxTime : DEFAULT_MINUTES
  return new Date(start.getTime() + Math.min(DEFAULT_MINUTES, minutes) * 60_000)
}

const toDraft = (title: string, start: Date, end: Date): BookingEventDraft => ({
  title,
  startDate: formatAsDate(start),
  startTime: formatAsTime(start),
  endDate: formatAsDate(end),
  endTime: formatAsTime(end)
})

function openCreate(start: Date, end: Date, adjustedNotice = '') {
  apiError.value = ''
  notice.value = adjustedNotice
  draft.value = toDraft('', start, end)
  modalOpen.value = true
}

const onAddBooking = () => {
  const start = earliestStart()
  openCreate(start, defaultEnd(start))
}

const onDragCreate = ({ start, end }: SchedulerCreatePayload) => {
  const earliest = earliestStart()
  const adjusted = start.getTime() < earliest.getTime()
  const from = adjusted ? earliest : start
  const to = end.getTime() > from.getTime() ? end : defaultEnd(from)
  const taken = events.value.some(
    (event) => event.layer === 'bookings' && toDate(event.start) < to && toDate(event.end) > from
  )
  if (taken) {
    toast.error(t('components.bookings.item.modal.create.overlap'))
    return
  }
  openCreate(
    from,
    to,
    adjusted
      ? t('components.bookings.item.modal.create.start-adjusted', {
          time: formatAsTime(from),
          minutes: Math.max(LEAD_MINUTES, priority.value.forbidTime)
        })
      : ''
  )
}

const closeModal = () => {
  modalOpen.value = false
  apiError.value = ''
}

const detail = reactive({
  open: false,
  mode: 'edit' as 'edit' | 'details',
  bookingId: '',
  draft: toDraft('', new Date(), new Date()),
  step: null as BookingConfirmStep | null,
  notice: '',
  error: ''
})
const stepAction = shallowRef<(() => void) | null>(null)

const bookingById = (id: string) =>
  events.value.find((event) => event.id === id && event.layer === 'bookings')

function openDetail(
  booking: BookingSchedulerEvent,
  start = toDate(booking.start),
  end = toDate(booking.end),
  notice = ''
) {
  Object.assign(detail, {
    open: true,
    mode: editable(booking, new Date()) ? 'edit' : 'details',
    bookingId: booking.id,
    draft: toDraft(booking.title, start, end),
    step: null,
    notice,
    error: ''
  })
  stepAction.value = null
}

const onEventClick = ({ event }: { event: SchedulerEvent }) => {
  const booking = bookingById(event.id)
  if (!booking || !canManage(booking)) return
  openDetail(booking)
}

const closeDetail = () => {
  detail.open = false
  detail.notice = ''
  detail.error = ''
  pending.value = null
}

function showStep(step: BookingConfirmStep, action: () => void) {
  detail.error = ''
  detail.step = step
  stepAction.value = action
}

function onBack() {
  detail.step = null
  detail.error = ''
  stepAction.value = null
  pending.value = null
}

const ruleError = (reason: BookingRuleError) => {
  const keys: Record<BookingRuleError, string> = {
    locked: 'components.bookings.errors.locked',
    'too-soon': 'components.bookings.errors.too-soon',
    'end-before-start': 'components.bookings.errors.end-before-start',
    'too-short': 'components.bookings.errors.minimum-time',
    'too-long': 'components.bookings.errors.too-long',
    overlap: 'components.bookings.item.modal.create.overlap',
    full: 'components.bookings.errors.full'
  }
  const minutes = reason === 'too-long' ? priority.value.maxTime : leadMinutes()
  return t(keys[reason], { minutes })
}

function requestChange(
  booking: BookingSchedulerEvent,
  start: Date,
  end: Date,
  title: string,
  report: (message: string) => void,
  open?: () => void
) {
  const reason = validateBookingChange({
    start,
    end,
    now: new Date(),
    leadMinutes: leadMinutes(),
    maxMinutes: priority.value.maxTime,
    bookings: events.value.filter((event) => event.layer === 'bookings'),
    fullWindows: events.value.filter((event) => event.full),
    current: booking
  })
  if (reason) return report(ruleError(reason))
  const sameDates =
    start.getTime() === toDate(booking.start).getTime() &&
    end.getTime() === toDate(booking.end).getTime()
  if (sameDates && title === booking.title) return closeDetail()
  open?.()

  const update = () =>
    updateEvent.mutate(
      {
        path: { booking_id: booking.id },
        body: { title, start: start.toISOString(), end: end.toISOString() }
      },
      {
        onSuccess: () => {
          closeDetail()
          toast.success(t('components.bookings.item.modal.edit.success'))
        },
        onError: (error: unknown) => {
          detail.error = describeApiError(error, i18n, 'booking')
        },
        onSettled: () => {
          pending.value = null
        }
      }
    )
  if (sameDates) return update()

  pending.value = { bookingId: booking.id, start, end }
  const formatDate = new Intl.DateTimeFormat(i18n.locale.value, {
    dateStyle: 'medium',
    timeStyle: 'short'
  }).format
  const touchesOverridable = overridable.value.some(
    (window) => window.start < end && window.end > start
  )
  showStep(
    {
      title: t('components.bookings.item.confirm.change-title'),
      description: t('components.bookings.item.confirm.change-dates', {
        start: formatDate(start),
        end: formatDate(end)
      }),
      alert: touchesOverridable
        ? {
            variant: 'warning',
            text: t('components.bookings.item.modal.create.overridable-warning')
          }
        : undefined,
      action: t('components.bookings.item.confirm.change')
    },
    update
  )
}

const onEventChange = ({ event, ...dropped }: SchedulerEventChange) => {
  const booking = bookingById(event.id)
  if (!booking) return
  const { start, end, adjusted } = fitToNotice(dropped, {
    now: new Date(),
    leadMinutes: leadMinutes(),
    earliest: earliestStart(),
    current: booking
  })
  const notice = adjusted
    ? t('components.bookings.item.modal.create.start-adjusted', {
        time: formatAsTime(start),
        minutes: leadMinutes()
      })
    : ''
  requestChange(
    booking,
    start,
    end,
    booking.title,
    (message) => toast.warning(message),
    () => openDetail(booking, start, end, notice)
  )
}

const draftDate = (date: string, time: string, unchanged: Date) =>
  date === formatAsDate(unchanged) && time === formatAsTime(unchanged)
    ? unchanged
    : toLocalDate(date, time)

const submitChange = (value: BookingEventDraft) => {
  detail.error = ''
  const booking = bookingById(detail.bookingId)
  if (!booking) return
  requestChange(
    booking,
    draftDate(value.startDate, value.startTime, toDate(booking.start)),
    draftDate(value.endDate, value.endTime, toDate(booking.end)),
    value.title.trim() || itemName.value,
    (message) => {
      detail.error = message
    }
  )
}

const confirmDelete = () => {
  if (!detail.bookingId) return
  detail.error = ''
  deleteEvent.mutate(
    { path: { booking_id: detail.bookingId } },
    {
      onSuccess: () => {
        closeDetail()
        toast.success(t('components.bookings.item.modal.delete.success'))
      },
      onError: (error: unknown) => {
        detail.error = describeApiError(error, i18n, 'booking')
      }
    }
  )
}

const submitBooking = (value: BookingEventDraft) => {
  apiError.value = ''
  createEvent.mutate(
    {
      body: {
        item_id: itemId.value,
        item_type: itemType.value,
        title: value.title.trim() || null,
        start: toLocalDate(value.startDate, value.startTime).toISOString(),
        end: toLocalDate(value.endDate, value.endTime).toISOString()
      }
    },
    {
      onSuccess: () => {
        closeModal()
        toast.success(t('components.bookings.item.modal.create.success'))
      },
      onError: (error: unknown) => {
        apiError.value = describeApiError(error, i18n, 'booking')
      }
    }
  )
}
</script>

<template>
  <PageContainer>
    <h2 v-if="itemName" class="flex items-center gap-2 text-lg font-semibold text-gray-warm-900">
      <span
        aria-hidden="true"
        data-slot="booking-item-swatch"
        class="inline-block size-3 rounded-full"
        :class="bookingItemColor(itemId).swatch"
      />
      {{ itemName }}
    </h2>
    <EmptyState
      v-if="noGpuProfile"
      data-slot="booking-no-gpu-profile"
      :title="t('components.bookings.item.no-gpu-profile.title')"
      :description="t(`components.bookings.item.no-gpu-profile.${itemType}`)"
    />
    <div
      v-else-if="priorityPending"
      data-slot="booking-loading"
      class="flex flex-col gap-4 rounded-lg border border-gray-warm-300 bg-base-white px-8 py-4"
    >
      <Skeleton class="h-6 w-2/3" />
      <Skeleton class="h-96 w-full" />
    </div>
    <div
      v-else
      class="flex flex-col gap-4 rounded-lg border border-gray-warm-300 bg-base-white px-8 py-4"
    >
      <div
        v-if="loadError"
        data-slot="booking-load-error"
        class="flex items-center gap-3 py-2 text-error-700"
      >
        <span>{{ loadErrorMessage }}</span>
        <Button hierarchy="secondary-gray" size="sm" @click="retry">
          {{ t('components.calendar.retry') }}
        </Button>
      </div>
      <template v-else>
        <BookingStatusBar
          :priority="priority"
          :next-booking="nextBooking"
          @add-booking="onAddBooking"
        />
        <p
          v-if="nothingBookable"
          data-slot="booking-nothing-bookable"
          class="text-sm text-gray-warm-600"
        >
          {{
            t(
              allBooked
                ? 'components.bookings.item.all-booked'
                : 'components.bookings.item.nothing-bookable'
            )
          }}
        </p>
        <BookingScheduler
          v-model:view="view"
          v-model:anchor="anchor"
          :events="visibleEvents"
          @drag-create="onDragCreate"
          @event-click="onEventClick"
          @event-change="onEventChange"
        >
          <template #toolbar>
            <div class="flex flex-wrap items-center gap-2">
              <Button
                hierarchy="secondary-gray"
                size="sm"
                :aria-pressed="layers.availability"
                @click="toggleLayer('availability')"
              >
                <span
                  class="mr-2 inline-block size-2 rounded-full"
                  :class="layers.availability ? 'bg-success-500' : 'bg-gray-warm-300'"
                />
                {{ t('components.bookings.item.split-labels.availability') }}
              </Button>
              <Button
                hierarchy="secondary-gray"
                size="sm"
                :aria-pressed="layers.bookings"
                @click="toggleLayer('bookings')"
              >
                <span
                  class="mr-2 inline-block size-2 rounded-full"
                  :class="layers.bookings ? 'bg-brand-600' : 'bg-gray-warm-300'"
                />
                {{ t('components.bookings.item.split-labels.bookings') }}
              </Button>
            </div>
          </template>
        </BookingScheduler>
      </template>
    </div>
    <BookingEventModal
      :open="modalOpen"
      :draft="draft"
      :submitting="createEvent.isPending.value"
      :api-error="apiError"
      :notice="notice"
      :overridable-windows="overridable"
      @close="closeModal"
      @submit="submitBooking"
    />
    <BookingEventModal
      :open="detail.open"
      :mode="detail.mode"
      :locked="detail.mode === 'details'"
      :draft="detail.draft"
      :step="detail.step"
      :submitting="updateEvent.isPending.value"
      :deleting="deleteEvent.isPending.value"
      :api-error="detail.error"
      :notice="detail.notice"
      :overridable-windows="overridable"
      @close="closeDetail"
      @submit="submitChange"
      @delete="confirmDelete"
      @back="onBack"
      @confirm="stepAction?.()"
    />
  </PageContainer>
</template>

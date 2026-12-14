<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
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
import { toLocalDate, type BookingEventDraft } from '@/lib/booking/schema'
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

const visibleEvents = computed<BookingSchedulerEvent[]>(() =>
  [...events.value, ...unavailable.value].filter((event) => layers[event.layer])
)

const LEAD_MINUTES = 5
const SNAP_MINUTES = 15
const DEFAULT_MINUTES = 60

const { createEvent, deleteEvent } = useBookingMutations()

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

function openCreate(start: Date, end: Date, adjustedNotice = '') {
  apiError.value = ''
  notice.value = adjustedNotice
  draft.value = {
    title: '',
    startDate: formatAsDate(start),
    startTime: formatAsTime(start),
    endDate: formatAsDate(end),
    endTime: formatAsTime(end)
  }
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

const selected = ref<{ id: string; draft: BookingEventDraft } | null>(null)
const detailError = ref('')

// Whoever sees a deployment's bookings owns or co-owns it, and may delete any of them.
const canDelete = (booking: BookingSchedulerEvent) => {
  const role = authStore.user?.role_id
  return (
    itemType.value === 'deployment' ||
    role === 'admin' ||
    role === 'manager' ||
    booking.userId === authStore.user?.user_id
  )
}

const onEventClick = ({ event }: { event: SchedulerEvent }) => {
  const booking = visibleEvents.value.find((candidate) => candidate.id === event.id)
  if (!booking || booking.layer !== 'bookings' || !canDelete(booking)) return
  detailError.value = ''
  const start = toDate(booking.start)
  const end = toDate(booking.end)
  selected.value = {
    id: booking.id,
    draft: {
      title: booking.title,
      startDate: formatAsDate(start),
      startTime: formatAsTime(start),
      endDate: formatAsDate(end),
      endTime: formatAsTime(end)
    }
  }
}

const closeDetail = () => {
  selected.value = null
  detailError.value = ''
}

const confirmDelete = () => {
  if (!selected.value) return
  detailError.value = ''
  deleteEvent.mutate(
    { path: { booking_id: selected.value.id } },
    {
      onSuccess: () => {
        closeDetail()
        toast.success(t('components.bookings.item.modal.delete.success'))
      },
      onError: (error: unknown) => {
        detailError.value = describeApiError(error, i18n, 'booking')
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
      :open="selected !== null"
      mode="details"
      :draft="selected?.draft ?? draft"
      :deleting="deleteEvent.isPending.value"
      :api-error="detailError"
      @close="closeDetail"
      @delete="confirmDelete"
    />
  </PageContainer>
</template>

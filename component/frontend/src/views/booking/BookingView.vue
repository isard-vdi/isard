<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'

import BookingScheduler from '@/components/booking/BookingScheduler.vue'
import BookingStatusBar, { type NextBooking } from '@/components/booking/BookingStatusBar.vue'
import { EmptyState, PageContainer } from '@/components/page'
import { computeRange, type SchedulerView } from '@/components/scheduler'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import {
  getAllDeploymentsOptions,
  getUserDesktopsOptions
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'
import {
  availabilityWindows,
  unavailableEvents,
  type BookingLayer,
  type BookingSchedulerEvent
} from '@/lib/booking/adapter'
import type { BookingItemType, BookingReturnType } from '@/lib/booking/constants'
import { bookingLoadError } from '@/lib/booking/load-error'
import { useItemBookings } from '@/composables/useBookingCalendar'
import { useBookingPriority } from '@/composables/useBookingPriority'

const route = useRoute()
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
const nothingBookable = computed(() => showsAvailability.value && windows.value.length === 0)
const allBooked = computed(() => nothingBookable.value && events.value.some((event) => event.full))

const unavailable = computed<BookingSchedulerEvent[]>(() =>
  showsAvailability.value ? unavailableEvents(visibleRange.value, events.value) : []
)

const visibleEvents = computed<BookingSchedulerEvent[]>(() =>
  [...events.value, ...unavailable.value].filter((event) => layers[event.layer])
)
</script>

<template>
  <PageContainer>
    <h2 v-if="itemName" class="text-lg font-semibold text-gray-warm-900">{{ itemName }}</h2>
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
          :show-add-booking="false"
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
          readonly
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
  </PageContainer>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import BookingEventModal from '@/components/booking/BookingEventModal.vue'
import BookingScheduler from '@/components/booking/BookingScheduler.vue'
import { Icon } from '@/components/icon'
import { PageContainer } from '@/components/page'
import { SearchableTags } from '@/components/searchable-tags'
import {
  computeRange,
  toDate,
  type SchedulerEvent,
  type SchedulerEventMenuItem,
  type SchedulerView
} from '@/components/scheduler'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { toast } from '@/components/ui/toast'
import { describeApiError } from '@/lib/api-errors'
import { formatAsDate, formatAsTime } from '@/lib/booking/date-utils'
import { bookingLoadError } from '@/lib/booking/load-error'
import { domainKindStyle } from '@/lib/domainKind'
import { bookingItemColor } from '@/lib/booking/item-color'
import type { BookingEventDraft } from '@/lib/booking/schema'
import { copyToClipboard } from '@/lib/utils'
import { useBookingMutations } from '@/composables/useBookingMutations'
import { useBookingSummary, type SummaryEvent } from '@/composables/useBookingSummary'

const i18n = useI18n()
const { t } = i18n

const view = ref<SchedulerView>('month')
const anchor = ref(new Date())
const visibleRange = computed(() => computeRange(view.value, anchor.value))
const range = computed(() => ({
  start: visibleRange.value.start.toISOString(),
  end: visibleRange.value.end.toISOString()
}))

const {
  events: allEvents,
  items: allItems,
  isPending,
  isError,
  error,
  refetch
} = useBookingSummary(range)
const loadErrorMessage = computed(() => bookingLoadError([error.value], i18n))

// The sidebar's desktops icon, not the persistent-desktop one: a booking is not about persistence.
const kindIcon = (type: 'desktop' | 'deployment') =>
  type === 'deployment' ? domainKindStyle('deployment').icon : 'monitor-02'

// Ids the user turned off; anything new shows by default.
const hidden = ref<string[]>([])
const shownIds = computed(() =>
  allItems.value.filter((item) => !hidden.value.includes(item.id)).map((item) => item.id)
)
const filterTags = computed(() =>
  allItems.value.map((item) => ({
    value: item.id,
    label: item.name,
    swatch: item.color.swatch,
    icon: kindIcon(item.type),
    group: t(`components.bookings.summary.filter.group-${item.type}`)
  }))
)
const setShown = (ids: string[]) => {
  hidden.value = allItems.value.map((item) => item.id).filter((id) => !ids.includes(id))
}
// Silent, as the other Copy ID menus.
const bookingIdMenu = (bookingId: string): SchedulerEventMenuItem[] => [
  {
    label: t('components.bookings.item.debug-options.copy-id'),
    onSelect: () => copyToClipboard(bookingId)
  }
]
// Every booking here opens its details, so every one offers its id.
const events = computed(() =>
  allEvents.value
    .filter((event) => !hidden.value.includes(event.itemId ?? ''))
    .map((event) => ({ ...event, menu: bookingIdMenu(event.id) }))
)

const { deleteEvent } = useBookingMutations()

const selected = ref<{ event: SummaryEvent; draft: BookingEventDraft } | null>(null)
const detailError = ref('')

const onEventClick = ({ event }: { event: SchedulerEvent }) => {
  const booking = events.value.find((candidate) => candidate.id === event.id)
  if (!booking) return
  detailError.value = ''
  const start = toDate(booking.start)
  const end = toDate(booking.end)
  selected.value = {
    event: booking,
    draft: {
      title: booking.bookingTitle,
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
    { path: { booking_id: selected.value.event.id } },
    {
      onSuccess: () => {
        closeDetail()
        toast.success(t('components.bookings.item.modal.delete.success'))
      },
      onError: (failure: unknown) => {
        detailError.value = describeApiError(failure, i18n, 'booking')
      }
    }
  )
}

const itemKind = computed(() =>
  selected.value?.event.itemType === 'deployment' ? 'deployment' : 'desktop'
)
</script>

<template>
  <!-- Down to 1rem from the bottom of the viewport: all of it less that, the page header (4rem) and
       the layout's top padding (2rem), over most of its bottom one (6rem). -->
  <PageContainer class="calendar-fit:-mb-20 calendar-fit:max-h-[calc(100svh-7rem)]">
    <div
      v-if="isPending"
      data-slot="booking-summary-loading"
      class="flex flex-col gap-4 rounded-lg border border-gray-warm-300 bg-base-white px-8 py-4"
    >
      <Skeleton class="h-6 w-2/3" />
      <Skeleton class="h-96 w-full" />
    </div>
    <div
      v-else
      class="flex flex-col gap-4 rounded-lg border border-gray-warm-300 bg-base-white px-8 py-4 calendar-fit:min-h-0 calendar-fit:flex-1 calendar-fit:pb-8"
    >
      <div
        v-if="isError"
        role="alert"
        data-slot="booking-summary-load-error"
        class="flex items-center gap-3 py-2 text-error-700"
      >
        <span>{{ loadErrorMessage }}</span>
        <Button hierarchy="secondary-gray" size="sm" @click="() => refetch()">
          {{ t('components.calendar.retry') }}
        </Button>
      </div>
      <template v-else>
        <p
          v-if="!allItems.length"
          role="status"
          data-slot="booking-summary-empty"
          class="text-sm text-gray-warm-600"
        >
          {{ t('components.bookings.summary.empty') }}
        </p>
        <p
          v-else-if="!events.length"
          role="status"
          data-slot="booking-summary-all-hidden"
          class="text-sm text-gray-warm-600"
        >
          {{ t('components.bookings.summary.filter.all-hidden') }}
        </p>
        <BookingScheduler
          v-model:view="view"
          v-model:anchor="anchor"
          readonly
          :events="events"
          @event-click="onEventClick"
        >
          <template v-if="allItems.length" #toolbar>
            <div data-slot="booking-summary-filter" class="w-64 max-w-full">
              <SearchableTags
                :tags="filterTags"
                :model-value="shownIds"
                :placeholder="t('components.bookings.summary.filter.placeholder')"
                :aria-label="t('components.bookings.summary.filter.label')"
                tags-display="wrap"
                :max-visible-tags="1"
                single-line
                content-class="w-96 max-w-[calc(100vw-2rem)]"
                @update:model-value="setShown"
              />
            </div>
          </template>
        </BookingScheduler>
      </template>
    </div>
    <BookingEventModal
      :open="selected !== null"
      mode="details"
      :booking-id="selected?.event.id"
      :draft="
        selected?.draft ?? {
          title: '',
          startDate: '',
          startTime: '',
          endDate: '',
          endTime: ''
        }
      "
      :deletable="selected?.event.manageable ?? false"
      :deleting="deleteEvent.isPending.value"
      :api-error="detailError"
      @close="closeDetail"
      @delete="confirmDelete"
    >
      <template v-if="selected" #details>
        <div
          data-slot="booking-summary-item"
          class="flex flex-wrap items-center justify-between gap-2"
        >
          <span class="flex items-center gap-2 font-semibold text-gray-warm-900">
            <span
              aria-hidden="true"
              class="inline-block size-3 rounded-full"
              :class="bookingItemColor(selected.event.itemId ?? '').swatch"
            />
            <Icon
              :name="kindIcon(itemKind)"
              size="sm"
              stroke-color="gray-warm-700"
              aria-hidden="true"
              data-slot="booking-summary-item-icon"
              :data-kind="itemKind"
            />
            {{ selected.event.itemName }}
          </span>
          <RouterLink
            v-if="selected.event.manageable"
            :to="{ name: 'booking', params: { type: itemKind, id: selected.event.itemId } }"
            class="text-sm font-medium text-brand-700 underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-700"
            @click="closeDetail"
          >
            {{ t(`components.bookings.summary.open-${itemKind}`) }}
          </RouterLink>
        </div>
      </template>
    </BookingEventModal>
  </PageContainer>
</template>

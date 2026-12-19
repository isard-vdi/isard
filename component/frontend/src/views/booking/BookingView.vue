<script setup lang="ts">
import { computed, reactive, ref, shallowRef } from 'vue'
import { useI18n } from 'vue-i18n'
import { RouterLink, useRoute } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'
import { useNow } from '@vueuse/core'

import BookingEventModal from '@/components/booking/BookingEventModal.vue'
import BookingItemGpus from '@/components/booking/BookingItemGpus.vue'
import BookingLayerToggle from '@/components/booking/BookingLayerToggle.vue'
import BookingScheduler from '@/components/booking/BookingScheduler.vue'
import BookingStatusBar, { type NextBooking } from '@/components/booking/BookingStatusBar.vue'
import DesktopImage from '@/components/desktops-data-table/parts/DesktopImage.vue'
import DomainImage from '@/components/domain/DomainImage.vue'
import { Icon } from '@/components/icon'
import { EmptyState, PageContainer } from '@/components/page'
import {
  computeRange,
  eachDayOfInterval,
  toDate,
  type SchedulerCreatePayload,
  type SchedulerDayMark,
  type SchedulerEvent,
  type SchedulerEventChange,
  type SchedulerEventMenuItem,
  type SchedulerTimeRules,
  type SchedulerView
} from '@/components/scheduler'
import { Button } from '@/components/ui/button'
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuTrigger
} from '@/components/ui/context-menu'
import { Separator } from '@/components/ui/separator'
import { Skeleton } from '@/components/ui/skeleton'
import { toast } from '@/components/ui/toast'
import {
  getAllDeploymentsOptions,
  getUserDesktopsOptions
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'
import {
  fadeWindow,
  overridableWindows,
  unavailableEvents,
  type BookingLayer,
  type BookingSchedulerEvent
} from '@/lib/booking/adapter'
import { describeApiError } from '@/lib/api-errors'
import { BOOKING_EDIT_ICON, type BookingItemType } from '@/lib/booking/constants'
import { formatAsDate, formatAsTime } from '@/lib/booking/date-utils'
import { daySlot, isClosedTime, lockedReason, timeSlot } from '@/lib/booking/day-slot'
import { bookingItemColor } from '@/lib/booking/item-color'
import { bookingLoadError } from '@/lib/booking/load-error'
import {
  fitToNotice,
  isBookingLocked,
  validateBookingChange,
  type BookingRuleError
} from '@/lib/booking/rules'
import { toLocalDate, type BookingConfirmStep, type BookingEventDraft } from '@/lib/booking/schema'
import { formatDuration } from '@/lib/booking/limits'
import { domainKindStyle } from '@/lib/domainKind'
import { copyToClipboard } from '@/lib/utils'
import { useItemBookings } from '@/composables/useBookingCalendar'
import { useBookingMutations } from '@/composables/useBookingMutations'
import { useBookingPriority } from '@/composables/useBookingPriority'
import { useGoBack } from '@/composables/useGoBack'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const authStore = useAuthStore()
const i18n = useI18n()
const { t } = i18n

const itemType = computed<BookingItemType>(() =>
  route.params.type === 'deployment' ? 'deployment' : 'desktop'
)
const itemId = computed(() => String(route.params.id ?? ''))

// The pages with a link to the bookings of an item.
const goBack = useGoBack(
  ['desktops', 'deployments', 'deployment', 'view-deployment', 'bookings-summary'],
  () => ({ name: itemType.value === 'deployment' ? 'deployments' : 'desktops' })
)

const view = ref<SchedulerView>('week')
const anchor = ref(new Date())
const visibleRange = computed(() => computeRange(view.value, anchor.value))
const range = computed(() => ({
  start: visibleRange.value.start.toISOString(),
  end: visibleRange.value.end.toISOString()
}))

const {
  events,
  isSuccess,
  isError,
  error: eventsError,
  refetch
} = useItemBookings(itemType, itemId, range)
const {
  priority,
  itemName,
  gpuProfiles,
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
const itemReady = computed(() => !noGpuProfile.value && !priorityPending.value)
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
// Both lists hold only the user's own items: someone else's has a name but no image or kind.
const desktop = computed(() =>
  itemType.value === 'desktop'
    ? desktops.data.value?.desktops?.find((candidate) => candidate.id === itemId.value)
    : undefined
)
const deployment = computed(() =>
  itemType.value === 'deployment'
    ? deployments.data.value?.deployments?.find((candidate) => candidate.id === itemId.value)
    : undefined
)
// No check of its own: whoever gets to see a deployment's bookings may open its page too.
const deploymentRoute = computed(() =>
  itemType.value === 'deployment'
    ? { name: 'deployment', params: { deploymentId: itemId.value } }
    : undefined
)
const itemPending = computed(() =>
  itemType.value === 'desktop' ? desktops.isPending.value : deployments.isPending.value
)
const itemTypeText = computed(() => {
  const type = t(`components.bookings.item.type.${itemType.value}`)
  const users = deployment.value?.total_users
  return users === undefined
    ? type
    : `${type} · ${t('components.bookings.item.type.users', { count: users }, users)}`
})
// The route tells a deployment apart, but not which kind of desktop it is: that one stays gray.
const unknownItemStyle = computed(() =>
  itemType.value === 'deployment'
    ? domainKindStyle('deployment')
    : { badge: 'bg-gray-warm-200', icon: 'monitor-02', iconColor: 'gray-warm-700' }
)
const nextBooking = computed<NextBooking | null>(() => {
  const item = desktop.value ?? deployment.value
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

const overridable = computed(() => (isSuccess.value ? overridableWindows(events.value) : []))

const unavailable = computed<BookingSchedulerEvent[]>(() =>
  isSuccess.value ? unavailableEvents(visibleRange.value, events.value) : []
)

const LEAD_MINUTES = 5
const SNAP_MINUTES = 15
const DEFAULT_MINUTES = 60

const now = useNow({ interval: 10_000 })
// Numbers, so that the events are drawn again only when one of them moves on.
const currentMinute = computed(() => Math.floor(now.value.getTime() / 60_000) * 60_000)
const bookableFrom = computed(() => earliestStart(now.value).getTime())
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

// Silent, as the other Copy ID menus.
const bookingIdMenu = (bookingId: string): SchedulerEventMenuItem[] => [
  {
    label: t('components.bookings.item.debug-options.copy-id'),
    onSelect: () => copyToClipboard(bookingId)
  }
]

const visibleEvents = computed<BookingSchedulerEvent[]>(() =>
  [
    ...events.value.map((event) => fadeWindow(event, new Date(bookableFrom.value))),
    ...unavailable.value
  ]
    .filter((event) => layers[event.layer])
    .map((event): BookingSchedulerEvent => {
      // Only the bookings that open the details, where Ctrl+Alt+I shows the id too.
      if (event.layer !== 'bookings' || !canManage(event)) return event
      const managed = { ...event, menu: bookingIdMenu(event.id) }
      if (!editable(event, new Date(currentMinute.value))) return managed
      const moved = pending.value?.bookingId === event.id ? pending.value : null
      return {
        ...managed,
        hoverIcon: BOOKING_EDIT_ICON,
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
const earliestStart = (now = new Date()) => {
  const lead = Math.max(LEAD_MINUTES, priority.value.forbidTime)
  const date = new Date(now.getTime() + lead * 60_000)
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

const defaultMinutes = () => {
  const start = new Date()
  return (defaultEnd(start).getTime() - start.getTime()) / 60_000
}
const slotOf = (day: Date) => daySlot(day, earliestStart(), defaultMinutes(), events.value)
const slotAt = (date: Date) => timeSlot(date, earliestStart(), defaultMinutes(), events.value)

const timeRules = computed<SchedulerTimeRules>(() => ({
  isTimeDisabled: (date) => isClosedTime(date, events.value),
  isTimeOffered: (date) => slotAt(date) !== undefined,
  offerLabel: t('components.bookings.item.status-bar.buttons.add-booking')
}))

// Times of the month view's days that can be booked; empty until the availability has loaded.
const bookableDays = computed(() => {
  if (view.value !== 'month' || !isSuccess.value) return new Set<number>()
  const { start, end } = visibleRange.value
  const days = eachDayOfInterval(start, new Date(end.getTime() - 1))
  return new Set(days.filter(slotOf).map((day) => day.getTime()))
})
const isDayDisabled = (day: Date) => !bookableDays.value.has(day.getTime())
// The white ring keeps days in a row apart: the grid lines are as light as the green.
const BOOKABLE_DAY_SHAPE = 'rounded-lg inset-ring-2 inset-ring-base-white'

const dayMark = (day: Date): SchedulerDayMark | undefined => {
  if (isDayDisabled(day)) return undefined
  // Hiding the availability does not stop the day from being booked: only the green goes.
  if (!layers.availability) {
    return {
      class: `${BOOKABLE_DAY_SHAPE} hover:bg-gray-warm-100`,
      icon: 'plus',
      iconClass: 'bg-gray-warm-600'
    }
  }
  return {
    class: `${BOOKABLE_DAY_SHAPE} bg-success-50 hover:bg-success-100`,
    label: t('components.bookings.item.event-titles.available'),
    icon: 'plus',
    iconClass: 'bg-success-700'
  }
}

// The month view gives the day; the day and week ones, the time too.
const onCellClick = ({ date }: { date: Date }) => {
  // Computed again: the page may have been open long enough for the slot to pass.
  const slot = view.value === 'month' ? slotOf(date) : slotAt(date)
  if (slot) openCreate(slot.start, slot.end)
  else if (view.value !== 'month') onLockedClick({ date })
}

const onLockedClick = ({ date }: { date: Date }) => {
  if (!isSuccess.value) return
  const reason = lockedReason(date, new Date(), earliestStart(), events.value)
  const time = formatDuration(Math.max(LEAD_MINUTES, priority.value.forbidTime), t)
  toast.warning(
    reason === 'booked'
      ? t('components.bookings.item.modal.create.overlap')
      : t(`components.bookings.item.locked.${reason}`, { time }),
    { id: 'booking-locked' }
  )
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
  <!-- Down to 1rem from the bottom of the viewport: all of it less that, the page header (4rem) and
       the layout's top padding (2rem), over most of its bottom one (6rem). -->
  <PageContainer class="calendar-fit:-mb-20 calendar-fit:max-h-[calc(100svh-7rem)]">
    <div class="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
      <div class="flex min-w-0 items-center gap-3">
        <Button
          icon="arrow-left"
          hierarchy="link-color"
          class="-my-4 w-min shrink-0 px-0"
          @click="goBack"
        >
          {{ t('layouts.single-page.go-back') }}
        </Button>
        <template v-if="itemReady && itemName">
          <Separator orientation="vertical" color="gray-warm-300" class="h-8 shrink-0" />
          <Skeleton v-if="itemPending" class="size-8 shrink-0 rounded-md" />
          <DesktopImage
            v-else-if="desktop"
            data-slot="booking-item-desktop"
            class="shrink-0"
            :desktop="desktop"
            @copy-to-clipboard="copyToClipboard"
          />
          <ContextMenu v-else>
            <ContextMenuTrigger as-child>
              <div
                v-if="deployment"
                data-slot="booking-item-deployment"
                class="flex shrink-0 items-center gap-1"
              >
                <span aria-hidden="true" class="h-8 w-[3px] rounded-full bg-secondary-2-500" />
                <DomainImage
                  :image-url="deployment.image?.url"
                  variant="compact"
                  class="size-8 shrink-0 rounded-md"
                />
              </div>
              <div
                v-else
                data-slot="booking-item-unknown"
                class="flex size-8 shrink-0 items-center justify-center rounded-md"
                :class="unknownItemStyle.badge"
              >
                <Icon
                  :name="unknownItemStyle.icon"
                  size="sm"
                  :stroke-color="unknownItemStyle.iconColor"
                  aria-hidden="true"
                />
              </div>
            </ContextMenuTrigger>
            <ContextMenuContent class="rounded-lg border border-gray-warm-300 bg-base-white">
              <ContextMenuItem @click="copyToClipboard(itemId)">
                {{ t('components.templates.delete-confirmation-modal.debug-options.copy-id') }}
              </ContextMenuItem>
            </ContextMenuContent>
          </ContextMenu>
          <div class="min-w-0">
            <h2 class="text-lg leading-6 font-semibold wrap-anywhere text-brand-700">
              <RouterLink
                v-if="deploymentRoute"
                :to="deploymentRoute"
                data-slot="booking-item-link"
                class="rounded-sm underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-700"
                >{{ itemName }}</RouterLink
              >
              <template v-else>{{ itemName }}</template>
            </h2>
            <div class="flex flex-wrap items-center gap-x-1.5 text-xs text-gray-warm-600">
              <div class="flex items-center gap-1">
                <Icon
                  :name="itemType === 'deployment' ? 'layout-alt-04' : 'monitor-02'"
                  size="xs"
                  stroke-color="gray-warm-600"
                  class="shrink-0"
                  aria-hidden="true"
                  data-slot="booking-item-type-icon"
                />
                <p data-slot="booking-item-type">{{ itemTypeText }}</p>
              </div>
              <template v-if="gpuProfiles.length">
                <span aria-hidden="true">·</span>
                <BookingItemGpus :profiles="gpuProfiles" />
              </template>
            </div>
          </div>
        </template>
      </div>
      <BookingStatusBar
        v-if="itemReady && !loadError"
        class="sm:ml-auto"
        :priority="priority"
        :next-booking="nextBooking"
      />
    </div>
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
      class="flex flex-col gap-4 rounded-lg border border-gray-warm-300 bg-base-white px-8 py-4 calendar-fit:min-h-0 calendar-fit:flex-1 calendar-fit:pb-8"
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
        <BookingScheduler
          v-model:view="view"
          v-model:anchor="anchor"
          :events="visibleEvents"
          :is-day-disabled="isDayDisabled"
          :day-mark="dayMark"
          :time-rules="timeRules"
          @cell-click="onCellClick"
          @locked-click="onLockedClick"
          @drag-create="onDragCreate"
          @event-click="onEventClick"
          @event-change="onEventChange"
        >
          <template #toolbar>
            <div class="flex flex-wrap items-center gap-2">
              <BookingLayerToggle
                :pressed="layers.availability"
                icon="clock-check"
                card-class="border-l-success-600 bg-success-50 text-success-900 hover:bg-success-100"
                @click="toggleLayer('availability')"
              >
                {{ t('components.bookings.item.split-labels.availability') }}
              </BookingLayerToggle>
              <BookingLayerToggle
                :pressed="layers.bookings"
                icon="calendar-check-01"
                :card-class="bookingItemColor(itemId).card"
                @click="toggleLayer('bookings')"
              >
                {{ t('components.bookings.item.split-labels.bookings') }}
              </BookingLayerToggle>
            </div>
          </template>
          <template #actions>
            <Separator orientation="vertical" color="gray-warm-300" class="mx-1 h-8" />
            <Button icon="plus" size="sm" @click="onAddBooking">
              {{ t('components.bookings.item.status-bar.buttons.add-booking') }}
            </Button>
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
      :booking-id="detail.bookingId"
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

<script lang="ts" setup>
import type { HTMLAttributes, Ref } from 'vue'
import { computed, ref, useSlots, watch } from 'vue'
import { useDateFormatter, useLocale } from 'reka-ui'
import { useNow, useVModel } from '@vueuse/core'
import { cn } from '@/lib/utils'
import { provideSchedulerContext } from './context'
import { addDays, addMonths, computeRange, isSameDay, startOfDay } from './helpers'
import type {
  SchedulerCreatePayload,
  SchedulerDragRange,
  SchedulerEvent,
  SchedulerEventChange,
  SchedulerSplit,
  SchedulerView
} from './types'
import { useEventDrag } from './useEventDrag'

interface Props {
  events: SchedulerEvent[]
  splits?: SchedulerSplit[]
  defaultView?: SchedulerView
  view?: SchedulerView
  defaultAnchor?: Date
  anchor?: Date
  allowedViews?: SchedulerView[]
  hourRange?: [number, number]
  snapToMinutes?: number
  disabledSplitIds?: string[]
  readonly?: boolean
  locale?: string
  label?: string
  scrollToHour?: number
  class?: HTMLAttributes['class']
}

const props = withDefaults(defineProps<Props>(), {
  splits: () => [],
  defaultView: 'week',
  allowedViews: () => ['day', 'week', 'month'],
  hourRange: () => [0, 24],
  snapToMinutes: 15,
  disabledSplitIds: () => [],
  readonly: false,
  label: 'Scheduler',
  scrollToHour: undefined
})

const emit = defineEmits<{
  'update:view': [view: SchedulerView]
  'update:anchor': [anchor: Date]
  eventClick: [payload: { event: SchedulerEvent; originalEvent: MouseEvent }]
  cellClick: [payload: { date: Date; splitId?: string }]
  /** A click on a time where nothing can start, in the day and week views. */
  lockedClick: [payload: { date: Date }]
  dragCreate: [payload: SchedulerCreatePayload]
  eventChange: [payload: SchedulerEventChange]
}>()

// view: controlled or uncontrolled
const view = useVModel(props, 'view', emit, {
  passive: true,
  defaultValue: props.defaultView
}) as unknown as Ref<SchedulerView>

// anchor: controlled or uncontrolled
const anchor = useVModel(props, 'anchor', emit, {
  passive: true,
  defaultValue: props.defaultAnchor ?? startOfDay(new Date())
}) as unknown as Ref<Date>

const range = computed(() => computeRange(view.value, anchor.value))

const eventDrag = useEventDrag({
  view,
  hourRange: () => props.hourRange,
  snapToMinutes: () => props.snapToMinutes,
  readonly: () => props.readonly,
  onChange: (change) => {
    const event = props.events.find((candidate) => candidate.id === change.event.id)
    emit('eventChange', { ...change, event: event ?? change.event })
  }
})

const events = computed(() => {
  const { start, end } = range.value
  const moving = eventDrag.preview.value
  const shown = moving
    ? props.events.map((e) =>
        e.id === moving.eventId ? { ...e, start: moving.start, end: moving.end } : e
      )
    : props.events
  return shown.filter((e) => {
    const eventStart = e.start instanceof Date ? e.start : new Date(e.start)
    const eventEnd = e.end instanceof Date ? e.end : new Date(e.end)
    return eventEnd >= start && eventStart <= end
  })
})

const hasEvents = computed(() => events.value.length > 0)

// Its time is on screen: a longer interval would leave it a minute behind the clock.
const now = useNow({ interval: 10_000 })

const splits = computed(() => props.splits.filter((s) => !s.hidden))
const hourRange = computed(() => props.hourRange)
const snapToMinutes = computed(() => props.snapToMinutes)
const allowedViews = computed(() => props.allowedViews)
const disabledSplitIds = computed(() => new Set(props.disabledSplitIds))
const readonly = computed(() => props.readonly)
// Open two hours before now so the current-time line is on screen, unless told otherwise.
const scrollToHour = computed(() => {
  if (props.scrollToHour !== undefined) return props.scrollToHour
  const [from, to] = hourRange.value
  return Math.min(Math.max(now.value.getHours() - 2, from), to - 1)
})

const fallbackLocale = useLocale()
const locale = computed(() => props.locale ?? fallbackLocale.value)

// Formatters
const formatter = useDateFormatter(locale.value)
watch(locale, (newLocale) => {
  formatter.setLocale(newLocale)
})

const formatHour = (h: number): string => {
  const d = new Date()
  d.setHours(h, 0, 0, 0)
  return formatter.custom(d, { hour: '2-digit', minute: '2-digit' })
}
const formatDayLabel = (d: Date): string =>
  formatter.custom(d, { weekday: 'short', day: 'numeric' })
const formatFullDay = (d: Date): string =>
  formatter.custom(d, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' })
const formatTime = (d: Date): string => formatter.custom(d, { hour: '2-digit', minute: '2-digit' })
const formatEventRange = (start: Date, end: Date): string => {
  if (isSameDay(start, end)) return `${formatTime(start)} – ${formatTime(end)}`
  const options: Intl.DateTimeFormatOptions = {
    day: 'numeric',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
    ...(start.getFullYear() !== end.getFullYear() && { year: 'numeric' })
  }
  return `${formatter.custom(start, options)} – ${formatter.custom(end, options)}`
}

const weekdays = computed<string[]>(() => {
  locale.value
  // Monday-first
  const monday = new Date(2000, 0, 3) // 2000-01-03 = Monday
  return Array.from({ length: 7 }, (_, i) =>
    formatter.custom(addDays(monday, i), { weekday: 'short' })
  )
})

const headingValue = computed(() => {
  locale.value
  if (view.value === 'day') {
    return formatFullDay(anchor.value)
  }
  if (view.value === 'week') {
    const { start } = range.value
    const end = addDays(start, 6)
    return `${formatter.custom(start, { day: 'numeric', month: 'short' })} – ${formatter.custom(end, { day: 'numeric', month: 'short', year: 'numeric' })}`
  }
  return formatter.custom(anchor.value, { month: 'long', year: 'numeric' })
})

const ariaLabel = computed(() => `${props.label}, ${headingValue.value}`)

// Navigation
function setView(v: SchedulerView) {
  view.value = v
}
function setAnchor(d: Date) {
  anchor.value = d
}
function goPrev() {
  if (view.value === 'day') anchor.value = addDays(anchor.value, -1)
  else if (view.value === 'week') anchor.value = addDays(anchor.value, -7)
  else anchor.value = addMonths(anchor.value, -1)
}
function goNext() {
  if (view.value === 'day') anchor.value = addDays(anchor.value, 1)
  else if (view.value === 'week') anchor.value = addDays(anchor.value, 7)
  else anchor.value = addMonths(anchor.value, 1)
}
function goToday() {
  anchor.value = startOfDay(new Date())
}

// Drag-create state
const dragRange = ref<SchedulerDragRange | null>(null)
const menuOpen = ref(false)

// Emit triggers (called by subcomponents via context)
function emitEventClick(event: SchedulerEvent, e: MouseEvent) {
  emit('eventClick', { event, originalEvent: e })
}
function emitCellClick(date: Date, splitId?: string) {
  emit('cellClick', { date, splitId })
}
function emitLockedClick(date: Date) {
  emit('lockedClick', { date })
}
function emitDragCreate(payload: SchedulerCreatePayload) {
  emit('dragCreate', payload)
}

function cellId(date: Date, splitId?: string): string {
  const k = `${date.getFullYear()}-${date.getMonth() + 1}-${date.getDate()}-${date.getHours()}-${date.getMinutes()}`
  return splitId ? `scheduler-cell-${k}-${splitId}` : `scheduler-cell-${k}`
}

const slots = useSlots()

provideSchedulerContext({
  view,
  anchor,
  range,
  events,
  splits,
  hourRange,
  snapToMinutes,
  allowedViews,
  disabledSplitIds,
  readonly,
  locale,
  scrollToHour,
  headingValue,
  formatHour,
  formatDayLabel,
  formatFullDay,
  formatTime,
  formatEventRange,
  weekdays,
  goPrev,
  goNext,
  goToday,
  setView,
  setAnchor,
  dragRange,
  preview: eventDrag.preview,
  interacting: eventDrag.interacting,
  startEventDrag: eventDrag.start,
  consumeEventClick: eventDrag.consumeClick,
  menuOpen,
  now,
  emitEventClick,
  emitCellClick,
  emitLockedClick,
  emitDragCreate,
  cellId,
  ariaLabel
})
import { TooltipProvider } from '@/components/ui/tooltip'
</script>

<template>
  <div
    data-slot="scheduler"
    :class="cn('flex flex-col gap-2 w-full h-full', props.class)"
    role="region"
    :aria-label="ariaLabel"
  >
    <TooltipProvider>
      <slot />
    </TooltipProvider>
    <template v-if="!hasEvents && slots.empty">
      <slot name="empty" />
    </template>
  </div>
</template>

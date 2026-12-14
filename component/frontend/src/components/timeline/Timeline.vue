<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { useDateFormatter, useLocale } from 'reka-ui'
import { useNow } from '@vueuse/core'
import { cn } from '@/lib/utils'
import { isSameDay, toDate } from '@/components/scheduler/helpers'
import { provideTimelineContext, type TimelinePreview, type TimelineViewport } from './context'
import { ZOOMS, ZOOM_CONFIG, buildColumns, columnX, dateAtX, isoWeek } from './helpers'
import type {
  TimelineCreatePayload,
  TimelineItem,
  TimelineItemChange,
  TimelineRange,
  TimelineRow,
  TimelineZoom
} from './types'

interface Props {
  rows: TimelineRow[]
  items: TimelineItem[]
  allowedZooms?: TimelineZoom[]
  readonly?: boolean
  locale?: string
  label?: string
  rowHeaderLabel?: string
  weekLabel?: (week: number) => string
  class?: HTMLAttributes['class']
}

const {
  rows,
  items,
  allowedZooms = ZOOMS,
  readonly = false,
  locale: localeProp,
  label = 'Timeline',
  rowHeaderLabel = '',
  weekLabel = (week: number) => `W${week}`,
  class: className
} = defineProps<Props>()

const zoom = defineModel<TimelineZoom>('zoom', { default: 'day' })

const emit = defineEmits<{
  rangeChange: [range: TimelineRange]
  itemClick: [payload: { item: TimelineItem; originalEvent: MouseEvent | KeyboardEvent }]
  itemChange: [payload: TimelineItemChange]
  cellClick: [payload: { rowId: string; date: Date }]
  dragCreate: [payload: TimelineCreatePayload]
}>()

const config = computed(() => ZOOM_CONFIG[zoom.value])
const columns = shallowRef<number[]>(buildColumns(zoom.value, new Date()))
const trackWidth = computed(() => (columns.value.length - 1) * config.value.columnWidth)

const x = (date: Date | string) => columnX(columns.value, config.value.columnWidth, date)
const dateAt = (px: number) => dateAtX(columns.value, config.value.columnWidth, px)

function recenter(center: Date) {
  columns.value = buildColumns(zoom.value, center)
}

watch(
  columns,
  (cols) => emit('rangeChange', { start: new Date(cols[0]), end: new Date(cols[cols.length - 1]) }),
  { immediate: true }
)

const viewport = shallowRef<TimelineViewport | null>(null)

watch(zoom, (next, previous) => {
  const center = viewport.value
    ? dateAtX(columns.value, ZOOM_CONFIG[previous].columnWidth, viewport.value.centerX())
    : new Date()
  recenter(center)
  void nextTick(() => viewport.value?.scrollToDate(center, 0.5))
})

const visibleItems = computed(() => {
  const first = columns.value[0]
  const last = columns.value[columns.value.length - 1]
  return items.filter(
    (item) => toDate(item.end).getTime() > first && toDate(item.start).getTime() < last
  )
})

const now = useNow({ interval: 60_000 })
const focusDate = ref(new Date())
const preview = ref<TimelinePreview | null>(null)
const createRange = ref<TimelineCreatePayload | null>(null)
const interacting = ref(false)

const fallbackLocale = useLocale()
const locale = computed(() => localeProp ?? fallbackLocale.value)
const formatter = useDateFormatter(locale.value)
watch(locale, (newLocale) => formatter.setLocale(newLocale))

const pad = (n: number) => String(n).padStart(2, '0')
const formatTime = (d: Date) => formatter.custom(d, { hour: '2-digit', minute: '2-digit' })
const formatDay = (d: Date) => formatter.custom(d, { day: 'numeric', month: 'short' })

function formatGroup(date: Date): string {
  if (zoom.value === 'hour') {
    return formatter.custom(date, {
      weekday: 'short',
      day: 'numeric',
      month: 'short',
      year: 'numeric'
    })
  }
  if (zoom.value === 'month') return formatter.custom(date, { year: 'numeric' })
  return formatter.custom(date, { month: 'long', year: 'numeric' })
}

function formatTick(date: Date): { small: string; main: string } {
  if (zoom.value === 'hour') return { small: '', main: pad(date.getHours()) }
  if (zoom.value === 'day') {
    return { small: formatter.custom(date, { weekday: 'narrow' }), main: String(date.getDate()) }
  }
  if (zoom.value === 'week') return { small: weekLabel(isoWeek(date)), main: formatDay(date) }
  return { small: '', main: formatter.custom(date, { month: 'short' }) }
}

function formatRange(start: Date, end: Date): string {
  const thisYear = new Date().getFullYear()
  const withYear = start.getFullYear() !== thisYear || end.getFullYear() !== thisYear
  const formatDate = (d: Date) =>
    formatter.custom(d, { day: 'numeric', month: 'short', ...(withYear && { year: 'numeric' }) })
  if (isSameDay(start, end))
    return `${formatDate(start)}, ${formatTime(start)} – ${formatTime(end)}`
  return `${formatDate(start)} ${formatTime(start)} – ${formatDate(end)} ${formatTime(end)}`
}

const ariaLabel = computed(() => {
  locale.value
  return `${label}, ${formatGroup(focusDate.value)}`
})

provideTimelineContext({
  zoom,
  allowedZooms: computed(() => allowedZooms),
  config,
  columns,
  trackWidth,
  rows: computed(() => rows),
  items: visibleItems,
  readonly: computed(() => readonly),
  locale,
  rowHeaderLabel: computed(() => rowHeaderLabel),
  now,
  focusDate,
  preview,
  createRange,
  interacting,
  x,
  dateAt,
  formatGroup,
  formatTick,
  formatRange,
  setZoom: (value) => {
    zoom.value = value
  },
  recenter,
  registerViewport: (value) => {
    viewport.value = value
  },
  scrollToDate: (date) => void viewport.value?.scrollToDate(date),
  goToday: () => void viewport.value?.goToday(),
  emitItemClick: (item, originalEvent) => emit('itemClick', { item, originalEvent }),
  emitItemChange: (change) => emit('itemChange', change),
  emitCellClick: (rowId, date) => emit('cellClick', { rowId, date }),
  emitDragCreate: (payload) => emit('dragCreate', payload)
})
</script>

<template>
  <div
    data-slot="timeline"
    :class="cn('flex w-full flex-col gap-2', className)"
    role="region"
    :aria-label="ariaLabel"
  >
    <slot />
  </div>
</template>

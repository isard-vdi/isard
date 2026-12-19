<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { computed, ref, useTemplateRef } from 'vue'
import { cn } from '@/lib/utils'
import { injectSchedulerContext } from './context'
import {
  isSameDay,
  layoutSegments,
  segmentsForDay,
  segmentStyle,
  snapMinutes,
  TODAY_CLASS,
  type PlacedSegment
} from './helpers'
import SchedulerTimeAxis from './SchedulerTimeAxis.vue'
import SchedulerSplitHeader from './SchedulerSplitHeader.vue'
import SchedulerEvent from './SchedulerEvent.vue'
import SchedulerNowIndicator from './SchedulerNowIndicator.vue'
import SchedulerTimeGuide from './SchedulerTimeGuide.vue'
import type { SchedulerSplit } from './types'
import { DRAG_THRESHOLD } from './useEventDrag'
import { useScrollToHour } from './useScrollToHour'
import { useTimeGuide, type SchedulerTimeRules } from './useTimeGuide'

const props = defineProps<SchedulerTimeRules & { class?: HTMLAttributes['class'] }>()
const ctx = injectSchedulerContext()
const { guide, moveGuide, clearGuide } = useTimeGuide(props)
useScrollToHour(useTemplateRef<HTMLElement>('root'))

const day = computed(() => ctx.anchor.value)
const isToday = computed(() => isSameDay(day.value, ctx.now.value))

const lanes = computed<SchedulerSplit[]>(() =>
  ctx.splits.value.length > 0 ? ctx.splits.value : [{ id: '__default', label: '' }]
)
const hasLaneHeader = computed(() => lanes.value.length > 1 || lanes.value[0]?.id !== '__default')

function placedForLane(splitId: string): PlacedSegment[] {
  const laneEvents = ctx.events.value.filter((e) =>
    splitId === '__default' ? !e.splitId : e.splitId === splitId
  )
  return layoutSegments(segmentsForDay(laneEvents, day.value, ctx.hourRange.value))
}

const hourFrom = computed(() => ctx.hourRange.value[0])
const hourTo = computed(() => ctx.hourRange.value[1])
const totalMinutes = computed(() => (hourTo.value - hourFrom.value) * 60)

const laneRefs = ref<Map<string, HTMLElement>>(new Map())

function setLaneRef(splitId: string, el: HTMLElement | null) {
  if (el) laneRefs.value.set(splitId, el)
  else laneRefs.value.delete(splitId)
}

function pointerToDateTime(splitId: string, clientY: number, snap = ctx.snapToMinutes.value): Date {
  const el = laneRefs.value.get(splitId)
  if (!el) return new Date(day.value)
  const rect = el.getBoundingClientRect()
  const ratio = Math.max(0, Math.min(1, (clientY - rect.top) / rect.height))
  const minutesFromTop = ratio * totalMinutes.value
  const snapped = snapMinutes(minutesFromTop, snap)
  const date = new Date(day.value)
  date.setHours(hourFrom.value, 0, 0, 0)
  date.setMinutes(snapped)
  return date
}

const dragStart = ref<{
  date: Date
  splitId: string
  originX: number
  originY: number
  moved: boolean
} | null>(null)
let clickHandledByPointer = false

function onCellClick(splitId: string, hourIndex: number) {
  if (clickHandledByPointer) {
    clickHandledByPointer = false
    return
  }
  if (lockedPress) return
  if (dragStart.value) return
  if (ctx.readonly.value) return
  if (ctx.disabledSplitIds.value.has(splitId)) return
  const date = new Date(day.value)
  date.setHours(hourFrom.value + hourIndex, 0, 0, 0)
  if (props.isTimeDisabled?.(date)) return
  ctx.emitCellClick(date, splitId === '__default' ? undefined : splitId)
}

function trackGuide(e: PointerEvent, splitId: string) {
  if (ctx.readonly.value || ctx.interacting.value || ctx.disabledSplitIds.value.has(splitId)) {
    clearGuide()
    return
  }
  moveGuide(
    e,
    splitId,
    pointerToDateTime(splitId, e.clientY, 1),
    pointerToDateTime(splitId, e.clientY)
  )
}

// The time pressed, when nothing can start there: the click that follows tells so.
let lockedPress: Date | null = null

function onLaneClick() {
  if (lockedPress) ctx.emitLockedClick(lockedPress)
  lockedPress = null
}

function onPointerDown(e: PointerEvent, splitId: string) {
  lockedPress = null
  clickHandledByPointer = false
  if (ctx.readonly.value) return
  if (e.button > 0) return
  if (ctx.disabledSplitIds.value.has(splitId)) return
  const time = pointerToDateTime(splitId, e.clientY, 1)
  if (props.isTimeDisabled?.(time)) {
    lockedPress = time
    return
  }
  if ((e.target as HTMLElement).closest?.('[data-slot="scheduler-event"]')) return
  const date = pointerToDateTime(splitId, e.clientY)
  clearGuide()
  dragStart.value = {
    date,
    splitId,
    originX: e.clientX,
    originY: e.clientY,
    moved: false
  }
  ctx.dragRange.value = {
    start: date,
    end: date,
    splitId: splitId === '__default' ? undefined : splitId
  }
  const target = e.target as HTMLElement
  if (target.setPointerCapture) target.setPointerCapture(e.pointerId)
}

function onPointerMove(e: PointerEvent, splitId: string) {
  if (!dragStart.value) {
    trackGuide(e, splitId)
    return
  }
  if (dragStart.value.splitId !== splitId) return
  const { originX, originY } = dragStart.value
  if (
    !dragStart.value.moved &&
    Math.hypot(e.clientX - originX, e.clientY - originY) < DRAG_THRESHOLD
  )
    return
  dragStart.value.moved = true
  const date = pointerToDateTime(splitId, e.clientY)
  const start = dragStart.value.date < date ? dragStart.value.date : date
  const end = dragStart.value.date < date ? date : dragStart.value.date
  ctx.dragRange.value = { start, end, splitId: splitId === '__default' ? undefined : splitId }
}

function onPointerUp(e: PointerEvent, splitId: string) {
  if (!dragStart.value || dragStart.value.splitId !== splitId) return
  const drag = ctx.dragRange.value
  const startInit = dragStart.value.date
  dragStart.value = null
  ctx.dragRange.value = null
  const target = e.target as HTMLElement
  if (target.releasePointerCapture) target.releasePointerCapture(e.pointerId)
  if (!drag) return
  // The browser sends a click after a drag too.
  clickHandledByPointer = true
  if (drag.start.getTime() === drag.end.getTime()) {
    ctx.emitCellClick(startInit, splitId === '__default' ? undefined : splitId)
  } else {
    ctx.emitDragCreate({
      start: drag.start,
      end: drag.end,
      splitId: splitId === '__default' ? undefined : splitId
    })
  }
}

function onPointerCancel() {
  dragStart.value = null
  ctx.dragRange.value = null
  clearGuide()
}

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && (dragStart.value || ctx.dragRange.value)) {
    dragStart.value = null
    ctx.dragRange.value = null
    // The cell pressed still gets the click when the mouse is released.
    clickHandledByPointer = true
    e.preventDefault()
  }
}
</script>

<template>
  <div
    v-if="ctx.view.value === 'day'"
    ref="root"
    data-slot="scheduler-day-view"
    tabindex="0"
    :class="
      cn(
        'grid grid-cols-[4rem_1fr] flex-1 overflow-y-auto focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-700',
        // The hours take the height to spare, not the headers.
        hasLaneHeader ? 'grid-rows-[auto_auto_1fr]' : 'grid-rows-[auto_1fr]',
        props.class
      )
    "
    @keydown="onKeydown"
  >
    <div
      class="col-span-2 sticky top-[var(--scheduler-sticky-top,0px)] z-10 bg-base-white border-b border-gray-warm-200 grid grid-cols-[4rem_1fr]"
    >
      <div></div>
      <div class="px-2 py-1 text-sm font-semibold text-gray-warm-700">
        <!-- The margin makes up for the padding, so the text stays put from one day to the next. -->
        <span
          data-slot="scheduler-day-label"
          :aria-current="isToday ? 'date' : undefined"
          :class="cn('inline-block', isToday && [TODAY_CLASS, '-ml-2'])"
          >{{ ctx.formatDayLabel(day) }}</span
        >
      </div>
    </div>
    <div
      v-if="hasLaneHeader"
      class="col-span-2 sticky top-[calc(var(--scheduler-sticky-top,0px)+1.75rem)] z-10 bg-base-white border-b border-gray-warm-100 grid grid-cols-[4rem_1fr]"
    >
      <div></div>
      <div class="grid" :style="{ gridTemplateColumns: `repeat(${lanes.length}, minmax(0, 1fr))` }">
        <SchedulerSplitHeader v-for="lane in lanes" :key="lane.id" :split="lane" />
      </div>
    </div>
    <SchedulerTimeAxis />
    <div
      class="grid relative"
      :style="{ gridTemplateColumns: `repeat(${lanes.length}, minmax(0, 1fr))` }"
    >
      <SchedulerNowIndicator :day="day" />
      <div
        v-for="lane in lanes"
        :key="lane.id"
        :ref="(el) => setLaneRef(lane.id, el as HTMLElement | null)"
        data-slot="scheduler-day-column"
        :data-split-id="lane.id"
        :class="
          cn(
            'relative isolate flex flex-col border-l border-gray-warm-200 first:border-l-0',
            guide?.lane === lane.id && (guide.locked ? 'cursor-not-allowed' : 'cursor-pointer'),
            dragStart && 'cursor-pointer'
          )
        "
        @pointerdown="(e) => onPointerDown(e, lane.id)"
        @pointermove="(e) => onPointerMove(e, lane.id)"
        @pointerup="(e) => onPointerUp(e, lane.id)"
        @click="onLaneClick"
        @pointercancel="onPointerCancel"
        @pointerleave="clearGuide"
      >
        <div
          v-for="h in hourTo - hourFrom"
          :key="h"
          data-slot="scheduler-day-cell"
          aria-hidden="true"
          :class="
            cn(
              'min-h-10 flex-1 border-t border-gray-warm-100',
              'hover:bg-gray-warm-50',
              ctx.disabledSplitIds.value.has(lane.id) && 'cursor-not-allowed opacity-50'
            )
          "
          @click="onCellClick(lane.id, h - 1)"
        />
        <SchedulerEvent
          v-for="segment in placedForLane(lane.id)"
          :key="segment.event.id"
          :event="segment.event"
          :segment="segment"
          class="absolute overflow-hidden"
          :style="segmentStyle(segment, day, ctx.hourRange.value)"
        >
          <template v-if="$slots.event" #default="slotProps">
            <slot name="event" v-bind="slotProps" />
          </template>
        </SchedulerEvent>
        <SchedulerTimeGuide
          v-if="guide?.lane === lane.id"
          :date="guide.date"
          :day="day"
          :locked="guide.locked"
          :label="props.offerLabel"
        />
        <div
          v-if="ctx.dragRange.value && (ctx.dragRange.value.splitId ?? '__default') === lane.id"
          class="absolute z-50 left-1 right-1 rounded-md border border-brand-700 bg-brand-100/40 text-brand-700 text-xs px-1 py-0.5 pointer-events-none flex items-center justify-center"
          :style="{
            top:
              (((ctx.dragRange.value.start.getHours() - hourFrom) * 60 +
                ctx.dragRange.value.start.getMinutes()) /
                totalMinutes) *
                100 +
              '%',
            height:
              ((ctx.dragRange.value.end.getTime() - ctx.dragRange.value.start.getTime()) /
                60000 /
                totalMinutes) *
                100 +
              '%'
          }"
        >
          {{ ctx.formatTime(ctx.dragRange.value.start) }} –
          {{ ctx.formatTime(ctx.dragRange.value.end) }}
        </div>
      </div>
    </div>
  </div>
</template>

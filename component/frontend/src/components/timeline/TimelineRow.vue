<script lang="ts" setup>
import { computed, useTemplateRef } from 'vue'
import { useEventListener } from '@vueuse/core'
import { injectTimelineContext } from './context'
import { cellStart, itemPlacement, snapDate, stackRowItems } from './helpers'
import TimelineItem from './TimelineItem.vue'
import type { TimelineRow } from './types'

const LANE_HEIGHT = 48
const LANE_TOP = 8

interface Props {
  row: TimelineRow
}
const { row } = defineProps<Props>()
const ctx = injectTimelineContext()
const track = useTemplateRef<HTMLElement>('track')

const rowItems = computed(() => ctx.items.value.filter((item) => item.rowId === row.id))
const stacked = computed(() => stackRowItems(rowItems.value))
const height = computed(() => LANE_TOP + stacked.value.count * LANE_HEIGHT)
const laneTop = (itemId: string) => LANE_TOP + (stacked.value.lanes.get(itemId) ?? 0) * LANE_HEIGHT

const ghost = computed(() => {
  const range = ctx.createRange.value
  if (!range || range.rowId !== row.id) return null
  const placement = itemPlacement(
    ctx.columns.value,
    ctx.config.value.columnWidth,
    range.start,
    range.end
  )
  return placement && { ...placement, label: ctx.formatRange(range.start, range.end) }
})

let anchor: Date | null = null

function pointerDate(e: PointerEvent): Date {
  const left = track.value?.getBoundingClientRect().left ?? 0
  return ctx.dateAt(e.clientX - left)
}

function reset() {
  anchor = null
  ctx.createRange.value = null
  ctx.interacting.value = false
}

function onPointerDown(e: PointerEvent) {
  if (ctx.readonly.value || e.button !== 0) return
  if ((e.target as HTMLElement).closest('[data-slot="timeline-item"]')) return
  anchor = cellStart(ctx.zoom.value, pointerDate(e))
  ctx.createRange.value = null
  ctx.interacting.value = true
  track.value?.setPointerCapture?.(e.pointerId)
}

function onPointerMove(e: PointerEvent) {
  if (!anchor) return
  const date = snapDate(ctx.zoom.value, pointerDate(e))
  if (Math.abs(date.getTime() - anchor.getTime()) < ctx.config.value.snapMs) {
    ctx.createRange.value = null
    return
  }
  const [start, end] = date < anchor ? [date, anchor] : [anchor, date]
  ctx.createRange.value = { rowId: row.id, start, end }
}

function onPointerUp(e: PointerEvent) {
  if (!anchor) return
  const range = ctx.createRange.value
  const date = anchor
  reset()
  track.value?.releasePointerCapture?.(e.pointerId)
  if (range) ctx.emitDragCreate(range)
  else ctx.emitCellClick(row.id, date)
}

useEventListener(window, 'keydown', (e: KeyboardEvent) => {
  if (e.key === 'Escape' && anchor) reset()
})
</script>

<template>
  <div
    data-slot="timeline-row"
    :data-row-id="row.id"
    class="relative flex border-b border-gray-warm-200"
  >
    <div
      data-slot="timeline-row-label"
      class="sticky left-0 z-10 w-(--timeline-label-width) shrink-0 border-r border-gray-warm-200 bg-base-white py-2 pr-3"
      :title="row.label"
    >
      <slot name="label" :row="row">
        <div class="line-clamp-2 text-sm font-semibold text-gray-warm-900">{{ row.label }}</div>
        <div v-if="row.description" class="truncate text-xs text-gray-warm-500">
          {{ row.description }}
        </div>
      </slot>
    </div>
    <div
      ref="track"
      data-slot="timeline-track"
      :class="[
        'relative shrink-0 touch-none hover:bg-gray-warm-50/50',
        !ctx.readonly.value && 'cursor-crosshair'
      ]"
      :style="{ width: `${ctx.trackWidth.value}px`, minHeight: `${height}px` }"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="onPointerUp"
      @pointercancel="reset"
    >
      <TimelineItem v-for="item in rowItems" :key="item.id" :item="item" :top="laneTop(item.id)">
        <template v-if="$slots.item" #default="slotProps">
          <slot name="item" v-bind="slotProps" />
        </template>
      </TimelineItem>
      <div
        v-if="ghost"
        data-slot="timeline-drag-ghost"
        role="status"
        aria-live="polite"
        class="pointer-events-none absolute z-[3] flex h-10 items-center justify-center overflow-hidden rounded-md border border-brand-700 bg-brand-100/60 px-1 text-xs font-semibold whitespace-nowrap text-brand-700"
        :style="{ left: `${ghost.left}px`, width: `${ghost.width}px`, top: `${LANE_TOP}px` }"
      >
        {{ ghost.label }}
      </div>
    </div>
  </div>
</template>

<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { computed, nextTick, onBeforeUnmount, onMounted, useTemplateRef } from 'vue'
import { cn } from '@/lib/utils'
import { injectTimelineContext } from './context'
import { periodStart } from './helpers'
import TimelineRow from './TimelineRow.vue'

const props = defineProps<{ class?: HTMLAttributes['class'] }>()
const ctx = injectTimelineContext()

const viewport = useTemplateRef<HTMLElement>('viewport')
const corner = useTemplateRef<HTMLElement>('corner')

const columnWidth = computed(() => ctx.config.value.columnWidth)
const px = (value: number) => `${value}px`

const columnsMeta = computed(() => {
  ctx.locale.value
  const zoom = ctx.zoom.value
  const cols = ctx.columns.value
  let previousGroup = ''
  return cols.slice(0, -1).map((start) => {
    const date = new Date(start)
    const group = ctx.formatGroup(date)
    const major = group !== previousGroup
    previousGroup = group
    return {
      key: start,
      group,
      major,
      tick: ctx.formatTick(date),
      weekend: zoom === 'day' && (date.getDay() === 0 || date.getDay() === 6)
    }
  })
})

const groups = computed(() => {
  const out: { key: number; label: string; span: number }[] = []
  for (const column of columnsMeta.value) {
    if (column.major) out.push({ key: column.key, label: column.group, span: 1 })
    else out[out.length - 1].span++
  }
  return out
})

const todayIndex = computed(() => {
  const now = ctx.now.value.getTime()
  const cols = ctx.columns.value
  return cols.findIndex((start, i) => i < cols.length - 1 && now >= start && now < cols[i + 1])
})

const nowX = computed(() => (todayIndex.value === -1 ? null : ctx.x(ctx.now.value)))

const visibleWidth = () => (viewport.value?.clientWidth ?? 0) - (corner.value?.offsetWidth ?? 0)

function updateFocus() {
  const el = viewport.value
  if (!el) return
  const width = columnWidth.value
  ctx.focusDate.value = ctx.dateAt(
    el.scrollLeft + (ctx.zoom.value === 'week' ? width - 1 : width / 2)
  )
}

async function scrollToDate(date: Date, align = 0) {
  const el = viewport.value
  if (!el) return
  const cols = ctx.columns.value
  const margin = Math.floor(cols.length / 8)
  const time = date.getTime()
  if (time < cols[margin] || time > cols[cols.length - 1 - margin]) {
    ctx.recenter(date)
    await nextTick()
  }
  el.scrollLeft = ctx.x(date) - visibleWidth() * align
  updateFocus()
}

async function goToday() {
  const now = new Date()
  await scrollToDate(periodStart(ctx.zoom.value, now))
  const el = viewport.value
  if (!el) return
  const visible = visibleWidth()
  if (ctx.x(now) > el.scrollLeft + visible - 60) {
    el.scrollLeft = ctx.x(now) - visible * 0.75
    updateFocus()
  }
}

async function settle() {
  const el = viewport.value
  if (!el) return
  const visible = visibleWidth()
  const nearEdge = el.scrollLeft < visible || el.scrollLeft > ctx.trackWidth.value - 2 * visible
  if (nearEdge && !ctx.interacting.value) {
    const center = ctx.dateAt(el.scrollLeft + visible / 2)
    ctx.recenter(center)
    await nextTick()
    el.scrollLeft = ctx.x(center) - visible / 2
  }
  updateFocus()
}

let frame = 0
function onScroll() {
  if (frame) return
  frame = requestAnimationFrame(() => {
    frame = 0
    void settle()
  })
}

onMounted(() => {
  ctx.registerViewport({
    centerX: () => (viewport.value?.scrollLeft ?? 0) + visibleWidth() / 2,
    scrollToDate,
    goToday
  })
  void goToday()
})

onBeforeUnmount(() => {
  cancelAnimationFrame(frame)
  ctx.registerViewport(null)
})
</script>

<template>
  <div
    ref="viewport"
    data-slot="timeline-grid"
    tabindex="0"
    :class="
      cn(
        'relative overflow-auto border-t border-gray-warm-200 [--timeline-label-width:13rem]',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-700',
        props.class
      )
    "
    @scroll.passive="onScroll"
  >
    <div
      class="relative"
      :style="{ width: `calc(var(--timeline-label-width) + ${ctx.trackWidth.value}px)` }"
    >
      <div
        data-slot="timeline-header"
        class="sticky top-0 z-20 flex border-b border-gray-warm-200 bg-base-white"
      >
        <div
          ref="corner"
          class="sticky left-0 z-10 flex w-(--timeline-label-width) shrink-0 items-end border-r border-gray-warm-200 bg-base-white pr-3 pb-2 text-xs font-semibold text-gray-warm-500"
        >
          {{ ctx.rowHeaderLabel.value }}
        </div>
        <div
          class="relative shrink-0"
          :style="{ width: px(ctx.trackWidth.value) }"
          aria-hidden="true"
        >
          <div class="flex">
            <div
              v-for="group in groups"
              :key="group.key"
              data-slot="timeline-group"
              class="h-7 shrink-0 border-l border-gray-warm-300"
              :style="{ width: px(group.span * columnWidth) }"
            >
              <span
                class="sticky left-[calc(var(--timeline-label-width)+0.25rem)] inline-block px-2 pt-1.5 text-xs font-bold whitespace-nowrap text-gray-warm-900"
              >
                {{ group.label }}
              </span>
            </div>
          </div>
          <div class="flex border-t border-gray-warm-200">
            <div
              v-for="(column, i) in columnsMeta"
              :key="column.key"
              data-slot="timeline-tick"
              :class="
                cn(
                  'h-9 shrink-0 overflow-hidden border-l border-gray-warm-200 pt-0.5 text-center text-xs leading-tight font-semibold whitespace-nowrap text-gray-warm-700',
                  column.weekend && 'bg-gray-warm-50',
                  i === todayIndex && 'bg-brand-50 text-brand-700'
                )
              "
              :style="{ width: px(columnWidth) }"
            >
              <small
                v-if="column.tick.small"
                :class="
                  cn(
                    'block text-[10px] font-medium text-gray-warm-500',
                    i === todayIndex && 'text-brand-700'
                  )
                "
              >
                {{ column.tick.small }}
              </small>
              {{ column.tick.main }}
            </div>
          </div>
          <span
            v-if="nowX !== null"
            class="absolute -bottom-1.5 z-[1] size-3 -translate-x-1/2 rounded-full bg-error-600 ring-2 ring-base-white"
            :style="{ left: px(nowX) }"
          />
        </div>
      </div>
      <div
        aria-hidden="true"
        class="pointer-events-none absolute inset-y-0 left-(--timeline-label-width) flex"
        :style="{ width: px(ctx.trackWidth.value) }"
      >
        <div
          v-for="column in columnsMeta"
          :key="column.key"
          :class="
            cn(
              'shrink-0 border-l border-gray-warm-100',
              column.major && 'border-gray-warm-300',
              column.weekend && 'bg-gray-warm-50'
            )
          "
          :style="{ width: px(columnWidth) }"
        />
      </div>
      <div
        v-if="nowX !== null"
        data-slot="timeline-now-indicator"
        aria-hidden="true"
        class="pointer-events-none absolute inset-y-0 z-[5] w-0.5 -translate-x-1/2 bg-error-600"
        :style="{ left: `calc(var(--timeline-label-width) + ${nowX}px)` }"
      />
      <TimelineRow v-for="row in ctx.rows.value" :key="row.id" :row="row">
        <template v-if="$slots.label" #label="slotProps">
          <slot name="label" v-bind="slotProps" />
        </template>
        <template v-if="$slots.item" #item="slotProps">
          <slot name="item" v-bind="slotProps" />
        </template>
      </TimelineRow>
    </div>
  </div>
</template>

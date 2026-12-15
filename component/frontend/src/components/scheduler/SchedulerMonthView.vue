<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { computed } from 'vue'
import { cn } from '@/lib/utils'
import { injectSchedulerContext } from './context'
import { addDays, eachDayOfInterval, overlapsDay } from './helpers'
import SchedulerEvent from './SchedulerEvent.vue'
import type { SchedulerEvent as TEvent } from './types'

const props = withDefaults(
  defineProps<{
    class?: HTMLAttributes['class']
    moreLabel?: (count: number) => string
  }>(),
  { class: undefined, moreLabel: (count: number) => `+${count} more` }
)
const ctx = injectSchedulerContext()

const allDays = computed<Date[]>(() => {
  const days = eachDayOfInterval(ctx.range.value.start, ctx.range.value.end)
  while (days.length < 42) {
    days.push(addDays(days[days.length - 1], 1))
  }
  return days.slice(0, 42)
})

const weeks = computed<Date[][]>(() => {
  const result: Date[][] = []
  for (let i = 0; i < 6; i++) {
    result.push(allDays.value.slice(i * 7, (i + 1) * 7))
  }
  return result
})

function eventsForDay(day: Date): TEvent[] {
  return ctx.events.value.filter((e) => overlapsDay(e, day))
}

function isCurrentMonth(d: Date): boolean {
  return d.getMonth() === ctx.anchor.value.getMonth()
}

function onCellClick(day: Date) {
  ctx.emitCellClick(day)
}
</script>

<template>
  <div
    v-if="ctx.view.value === 'month'"
    data-slot="scheduler-month-view"
    role="grid"
    tabindex="0"
    :class="
      cn(
        'flex flex-col flex-1 overflow-hidden focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-700',
        props.class
      )
    "
  >
    <div role="rowgroup" class="border-b border-gray-warm-200 bg-base-white">
      <div role="row" class="grid" :style="{ gridTemplateColumns: 'repeat(7, minmax(0, 1fr))' }">
        <div
          v-for="(label, i) in ctx.weekdays.value"
          :key="i"
          role="columnheader"
          class="px-2 py-1 text-sm font-semibold text-center text-gray-warm-700"
        >
          {{ label }}
        </div>
      </div>
    </div>
    <div role="rowgroup" class="flex-1 flex flex-col bg-gray-warm-200 gap-px">
      <div
        v-for="(week, wi) in weeks"
        :key="wi"
        role="row"
        class="grid min-h-24 flex-[1_0_auto] gap-px"
        :style="{ gridTemplateColumns: 'repeat(7, minmax(0, 1fr))' }"
      >
        <div v-for="day in week" :key="day.toISOString()" role="gridcell" class="flex">
          <!-- A div, not a button: the event cards inside are buttons, and controls cannot nest. -->
          <div
            data-slot="scheduler-month-day"
            :class="
              cn(
                'flex flex-col items-stretch text-left p-1 gap-0.5 bg-base-white w-full cursor-pointer',
                'hover:bg-gray-warm-50',
                !isCurrentMonth(day) && 'text-gray-warm-500'
              )
            "
            @click="onCellClick(day)"
          >
            <button
              type="button"
              data-slot="scheduler-month-day-number"
              class="self-end rounded-sm px-1 text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-700"
            >
              {{ day.getDate() }}
            </button>
            <SchedulerEvent
              v-for="event in eventsForDay(day).slice(0, 3)"
              :key="event.id"
              :event="event"
              class="relative !block w-full text-xs"
            >
              <template v-if="$slots.event" #default="slotProps">
                <slot name="event" v-bind="slotProps" />
              </template>
            </SchedulerEvent>
            <span v-if="eventsForDay(day).length > 3" class="text-xs text-gray-warm-500">{{
              props.moreLabel(eventsForDay(day).length - 3)
            }}</span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

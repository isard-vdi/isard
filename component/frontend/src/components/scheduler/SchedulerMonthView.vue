<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { computed } from 'vue'
import { Icon } from '@/components/icon'
import { cn } from '@/lib/utils'
import { injectSchedulerContext } from './context'
import { addDays, isSameDay, overlapsDay, toDate, TODAY_CLASS } from './helpers'
import SchedulerEvent from './SchedulerEvent.vue'
import SchedulerMonthMore from './SchedulerMonthMore.vue'
import type { SchedulerDayMark, SchedulerEvent as TEvent } from './types'

const props = withDefaults(
  defineProps<{
    class?: HTMLAttributes['class']
    moreLabel?: (count: number) => string
    /** Days that cannot be clicked. In a readonly scheduler none can. */
    isDayDisabled?: (day: Date) => boolean
    /** How to tell a day apart from the rest. */
    dayMark?: (day: Date) => SchedulerDayMark | undefined
  }>(),
  {
    class: undefined,
    moreLabel: (count: number) => `+${count} more`,
    isDayDisabled: () => false,
    dayMark: () => undefined
  }
)
const ctx = injectSchedulerContext()

const MAX_EVENTS = 3

const weeks = computed(() =>
  Array.from({ length: 6 }, (_, week) =>
    Array.from({ length: 7 }, (_, weekday) => {
      const date = addDays(ctx.range.value.start, week * 7 + weekday)
      return {
        date,
        mark: props.dayMark(date),
        clickable: isClickable(date),
        events: eventsForDay(date)
      }
    })
  )
)

function eventsForDay(day: Date): TEvent[] {
  // Background events mark hours, which the month does not show.
  return ctx.events.value
    .filter((e) => !e.background && overlapsDay(e, day))
    .sort((a, b) => toDate(a.start).getTime() - toDate(b.start).getTime())
}

function isCurrentMonth(d: Date): boolean {
  return d.getMonth() === ctx.anchor.value.getMonth()
}

function isToday(day: Date): boolean {
  return isSameDay(day, ctx.now.value)
}

function isClickable(day: Date): boolean {
  return !ctx.readonly.value && !props.isDayDisabled(day)
}

function onCellClick(day: Date) {
  if (!isClickable(day)) return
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
    <div role="rowgroup" class="sticky top-0 z-10 border-b border-gray-warm-200 bg-base-white">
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
        <div
          v-for="{ date: day, mark, clickable, events } in week"
          :key="day.toISOString()"
          role="gridcell"
          class="flex bg-base-white"
        >
          <!-- A div, not a button: the event cards inside are buttons, and controls cannot nest. -->
          <div
            data-slot="scheduler-month-day"
            :class="
              cn(
                'group/day relative flex flex-col items-stretch text-left p-1 gap-0.5 bg-base-white w-full',
                clickable && 'cursor-pointer hover:bg-gray-warm-50',
                // On a colour the lighter gray falls short of AA contrast.
                !isCurrentMonth(day) && (mark?.label ? 'text-gray-warm-600' : 'text-gray-warm-500'),
                mark?.class
              )
            "
            @click="onCellClick(day)"
          >
            <button
              type="button"
              data-slot="scheduler-month-day-number"
              :disabled="!clickable"
              :aria-current="isToday(day) ? 'date' : undefined"
              :class="
                cn(
                  'self-end rounded-sm px-1 text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-700',
                  isToday(day) && TODAY_CLASS
                )
              "
            >
              {{ day.getDate() }}<span v-if="mark?.label" class="sr-only">, {{ mark.label }}</span>
            </button>
            <!-- Only a hint: the whole cell is the click target, except for its events. -->
            <span
              v-if="mark?.icon && clickable"
              data-slot="scheduler-month-day-action"
              aria-hidden="true"
              :class="
                cn(
                  'pointer-events-none absolute flex items-center justify-center rounded-full opacity-0',
                  'group-hover/day:opacity-100 group-has-[[data-slot=scheduler-month-day-number]:focus-visible]/day:opacity-100',
                  'group-has-[[data-slot=scheduler-event]:hover]/day:opacity-0 group-has-[[data-slot=scheduler-month-more]:hover]/day:opacity-0',
                  // The events would cover it in the middle: it goes next to the number instead.
                  events.length ? 'left-1 top-1 size-5' : 'inset-0 m-auto size-8',
                  mark.iconClass
                )
              "
            >
              <Icon
                :name="mark.icon"
                :size="events.length ? 'xs' : 'md'"
                stroke-color="base-white"
                class="[&_path]:stroke-[3]"
              />
            </span>
            <SchedulerEvent
              v-for="event in events.slice(0, MAX_EVENTS)"
              :key="event.id"
              :event="event"
              class="relative !block w-full text-xs"
            >
              <template v-if="$slots.event" #default="slotProps">
                <slot name="event" v-bind="slotProps" />
              </template>
            </SchedulerEvent>
            <SchedulerMonthMore
              v-if="events.length > MAX_EVENTS"
              :day="day"
              :events="events"
              :label="props.moreLabel(events.length - MAX_EVENTS)"
            >
              <template v-if="$slots.event" #event="slotProps">
                <slot name="event" v-bind="slotProps" />
              </template>
            </SchedulerMonthMore>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

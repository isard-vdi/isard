<script setup lang="ts">
import { computed, useTemplateRef } from 'vue'
import { useI18n } from 'vue-i18n'
import { useElementSize } from '@vueuse/core'

import {
  Scheduler,
  SchedulerDayView,
  SchedulerHeading,
  SchedulerMonthView,
  SchedulerNextButton,
  SchedulerPrevButton,
  SchedulerTodayButton,
  SchedulerViewSwitcher,
  SchedulerWeekView,
  type SchedulerCreatePayload,
  type SchedulerDayMark,
  type SchedulerEvent,
  type SchedulerEventChange,
  type SchedulerTimeRules,
  type SchedulerView
} from '@/components/scheduler'
import { Separator } from '@/components/ui/separator'

interface Props {
  events: SchedulerEvent[]
  readonly?: boolean
  /** Days of the month view that cannot be clicked. */
  isDayDisabled?: (day: Date) => boolean
  /** How the month view marks a day. */
  dayMark?: (day: Date) => SchedulerDayMark | undefined
  /** What can be created where in the day and week views. */
  timeRules?: SchedulerTimeRules
}
const { events, readonly = false, isDayDisabled, dayMark, timeRules } = defineProps<Props>()

const view = defineModel<SchedulerView>('view', { required: true })
const anchor = defineModel<Date>('anchor', { required: true })

const emit = defineEmits<{
  cellClick: [payload: { date: Date }]
  lockedClick: [payload: { date: Date }]
  dragCreate: [payload: SchedulerCreatePayload]
  eventClick: [payload: { event: SchedulerEvent; originalEvent: MouseEvent }]
  eventChange: [payload: SchedulerEventChange]
}>()

const { t, locale } = useI18n()

// The day and week views show the whole day, but open at the 06:00 row: few book earlier.
const FIRST_HOUR = 6

const viewLabels = computed<Record<SchedulerView, string>>(() => ({
  day: t('components.calendar.views.day'),
  week: t('components.calendar.views.week'),
  month: t('components.calendar.views.month')
}))
const moreLabel = (count: number) => t('components.calendar.more', { count })

const toolbar = useTemplateRef<HTMLElement>('toolbar')
const { height: toolbarHeight } = useElementSize(toolbar, undefined, { box: 'border-box' })
// Where the day headers stick when the page scrolls: below the page header and the toolbar.
const stickyTop = computed(() => ({
  '--scheduler-sticky-top': `calc(var(--spacing-16) + ${toolbarHeight.value}px)`
}))

// With room enough the view scrolls inside, and its headers stick to its own top. Otherwise the
// whole page scrolls, and they stick below the toolbar.
const SCROLL_CLASS =
  'calendar-fit:overflow-x-hidden calendar-fit:overflow-y-auto calendar-fit:fade-bottom'
const TIME_VIEW_CLASS = `overflow-visible ${SCROLL_CLASS} calendar-fit:[--scheduler-sticky-top:0px]`
</script>

<template>
  <Scheduler
    v-model:view="view"
    v-model:anchor="anchor"
    :events="events"
    :readonly="readonly"
    :scroll-to-hour="FIRST_HOUR"
    :locale="locale"
    :label="t('components.calendar.label')"
    class="calendar-fit:min-h-0"
    :style="stickyTop"
    @cell-click="(payload) => emit('cellClick', payload)"
    @locked-click="(payload) => emit('lockedClick', payload)"
    @drag-create="(payload) => emit('dragCreate', payload)"
    @event-click="(payload) => emit('eventClick', payload)"
    @event-change="(payload) => emit('eventChange', payload)"
  >
    <div ref="toolbar" class="sticky top-16 z-20 bg-base-white">
      <div class="@container py-2">
        <div
          class="flex flex-wrap items-center justify-between gap-2 @7xl:grid @7xl:grid-cols-[1fr_auto_1fr]"
        >
          <div class="flex items-center gap-2">
            <SchedulerPrevButton
              class="hover:bg-gray-warm-200"
              :aria-label="t('components.calendar.previous')"
            />
            <SchedulerTodayButton>{{ t('components.calendar.today') }}</SchedulerTodayButton>
            <SchedulerNextButton
              class="hover:bg-gray-warm-200"
              :aria-label="t('components.calendar.next')"
            />
            <SchedulerHeading class="ml-1" />
          </div>
          <!-- Wide toolbar: in the middle column. Narrow: a row of its own below the others. -->
          <div class="order-last flex basis-full justify-start @7xl:order-none @7xl:justify-center">
            <slot name="toolbar" />
          </div>
          <div class="flex flex-wrap items-center gap-2 @7xl:flex-nowrap @7xl:justify-self-end">
            <SchedulerViewSwitcher
              :labels="viewLabels"
              :aria-label="t('components.calendar.views-label')"
            />
            <slot name="actions" />
          </div>
        </div>
      </div>
      <Separator />
    </div>
    <SchedulerWeekView v-bind="timeRules" :class="TIME_VIEW_CLASS" />
    <SchedulerDayView v-bind="timeRules" :class="TIME_VIEW_CLASS" />
    <SchedulerMonthView
      :class="SCROLL_CLASS"
      :more-label="moreLabel"
      :is-day-disabled="isDayDisabled"
      :day-mark="dayMark"
    />
  </Scheduler>
</template>

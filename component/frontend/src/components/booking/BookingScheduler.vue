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
  type SchedulerEvent,
  type SchedulerView
} from '@/components/scheduler'

interface Props {
  events: SchedulerEvent[]
  readonly?: boolean
}
const { events, readonly = false } = defineProps<Props>()

const view = defineModel<SchedulerView>('view', { required: true })
const anchor = defineModel<Date>('anchor', { required: true })

const emit = defineEmits<{
  cellClick: [payload: { date: Date }]
  dragCreate: [payload: SchedulerCreatePayload]
  eventClick: [payload: { event: SchedulerEvent; originalEvent: MouseEvent }]
}>()

const { t, locale } = useI18n()

const viewLabels = computed<Record<SchedulerView, string>>(() => ({
  day: t('components.calendar.views.day'),
  week: t('components.calendar.views.week'),
  month: t('components.calendar.views.month')
}))
const moreLabel = (count: number) => t('components.calendar.more', { count })

const toolbar = useTemplateRef<HTMLElement>('toolbar')
const { height: toolbarHeight } = useElementSize(toolbar, undefined, { box: 'border-box' })
const stickyTop = computed(() => ({
  '--scheduler-sticky-top': `calc(var(--spacing-16) + ${toolbarHeight.value}px)`
}))
</script>

<template>
  <Scheduler
    v-model:view="view"
    v-model:anchor="anchor"
    :events="events"
    :readonly="readonly"
    :locale="locale"
    :label="t('components.calendar.label')"
    :style="stickyTop"
    @cell-click="(payload) => emit('cellClick', payload)"
    @drag-create="(payload) => emit('dragCreate', payload)"
    @event-click="(payload) => emit('eventClick', payload)"
  >
    <div
      ref="toolbar"
      class="sticky top-16 z-20 flex flex-wrap items-center justify-between gap-2 bg-base-white py-2"
    >
      <div class="flex items-center gap-2">
        <SchedulerPrevButton :aria-label="t('components.calendar.previous')" />
        <SchedulerTodayButton>{{ t('components.calendar.today') }}</SchedulerTodayButton>
        <SchedulerNextButton :aria-label="t('components.calendar.next')" />
        <SchedulerHeading class="ml-1" />
      </div>
      <div class="flex flex-1 justify-center">
        <slot name="toolbar" />
      </div>
      <SchedulerViewSwitcher
        :labels="viewLabels"
        :aria-label="t('components.calendar.views-label')"
      />
    </div>
    <SchedulerWeekView class="overflow-visible" />
    <SchedulerDayView class="overflow-visible" />
    <SchedulerMonthView :more-label="moreLabel" />
  </Scheduler>
</template>

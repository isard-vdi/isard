<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import {
  Timeline,
  TimelineDatePicker,
  TimelineGrid,
  TimelineTodayButton,
  TimelineZoomSwitcher,
  type TimelineCreatePayload,
  type TimelineItem,
  type TimelineItemChange,
  type TimelineRange,
  type TimelineRow,
  type TimelineZoom
} from '@/components/timeline'

interface Props {
  rows: TimelineRow[]
  items: TimelineItem[]
  readonly?: boolean
}
const { rows, items, readonly = false } = defineProps<Props>()

const zoom = defineModel<TimelineZoom>('zoom', { required: true })

const emit = defineEmits<{
  rangeChange: [range: TimelineRange]
  itemClick: [payload: { item: TimelineItem; originalEvent: MouseEvent | KeyboardEvent }]
  itemChange: [change: TimelineItemChange]
  cellClick: [payload: { rowId: string; date: Date }]
  dragCreate: [payload: TimelineCreatePayload]
}>()

const { t, locale } = useI18n()

const zoomLabels = computed<Record<TimelineZoom, string>>(() => ({
  hour: t('components.timeline.zooms.hour'),
  day: t('components.timeline.zooms.day'),
  week: t('components.timeline.zooms.week'),
  month: t('components.timeline.zooms.month')
}))
const weekLabel = (week: number) => t('components.timeline.week-short', { number: week })
</script>

<template>
  <Timeline
    v-model:zoom="zoom"
    :rows="rows"
    :items="items"
    :readonly="readonly"
    :locale="locale"
    :label="t('components.planning.timeline.label')"
    :row-header-label="t('components.planning.timeline.row-header')"
    :week-label="weekLabel"
    @range-change="(range) => emit('rangeChange', range)"
    @item-click="(payload) => emit('itemClick', payload)"
    @item-change="(change) => emit('itemChange', change)"
    @cell-click="(payload) => emit('cellClick', payload)"
    @drag-create="(payload) => emit('dragCreate', payload)"
  >
    <div class="flex flex-wrap items-center justify-between gap-2 py-2">
      <div class="flex items-center gap-2">
        <TimelineTodayButton>{{ t('components.calendar.today') }}</TimelineTodayButton>
        <TimelineDatePicker />
      </div>
      <div class="flex items-center gap-2">
        <TimelineZoomSwitcher
          :labels="zoomLabels"
          :aria-label="t('components.timeline.zoom-label')"
        />
        <slot name="actions" />
      </div>
    </div>
    <TimelineGrid class="max-h-[calc(100dvh-16rem)]" />
  </Timeline>
</template>

<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { computed } from 'vue'
import { cn } from '@/lib/utils'
import { buttonVariants } from '@/components/ui/button'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { injectTimelineContext } from './context'
import type { TimelineZoom } from './types'

interface Props {
  class?: HTMLAttributes['class']
  labels?: Partial<Record<TimelineZoom, string>>
  ariaLabel?: string
}
const { class: className, labels = {}, ariaLabel = 'Zoom' } = defineProps<Props>()
const ctx = injectTimelineContext()

const defaultLabels: Record<TimelineZoom, string> = {
  hour: 'Hour',
  day: 'Day',
  week: 'Week',
  month: 'Month'
}
const labelFor = (zoom: TimelineZoom) => labels[zoom] ?? defaultLabels[zoom]

const itemClass = cn(
  buttonVariants({ hierarchy: 'secondary-gray', size: 'sm' }),
  'not-first:border-l-0 data-[state=on]:bg-gray-warm-100 data-[state=on]:text-gray-warm-900'
)

const modelValue = computed({
  get: () => ctx.zoom.value,
  set: (value) => {
    if (value) ctx.setZoom(value as TimelineZoom)
  }
})
</script>

<template>
  <div data-slot="timeline-zoom-switcher" :class="cn('inline-flex', className)">
    <ToggleGroup v-model="modelValue" type="single" :aria-label="ariaLabel">
      <ToggleGroupItem
        v-for="zoom in ctx.allowedZooms.value"
        :key="zoom"
        :value="zoom"
        :class="itemClass"
      >
        {{ labelFor(zoom) }}
      </ToggleGroupItem>
    </ToggleGroup>
  </div>
</template>

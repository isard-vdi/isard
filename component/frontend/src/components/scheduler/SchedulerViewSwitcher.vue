<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { computed } from 'vue'
import { cn } from '@/lib/utils'
import { Icon } from '@/components/icon'
import { buttonVariants } from '@/components/ui/button'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { injectSchedulerContext } from './context'
import type { SchedulerView } from './types'

const props = withDefaults(
  defineProps<{
    class?: HTMLAttributes['class']
    labels?: Partial<Record<SchedulerView, string>>
    ariaLabel?: string
  }>(),
  { class: undefined, labels: () => ({}), ariaLabel: 'Switch scheduler view' }
)
const ctx = injectSchedulerContext()

const defaultLabels: Record<SchedulerView, string> = {
  day: 'Day',
  week: 'Week',
  month: 'Month'
}
const VIEW_ICONS: Record<SchedulerView, string> = {
  day: 'calendar-date',
  week: 'columns-03',
  month: 'grid-01'
}
const labelFor = (view: SchedulerView) => props.labels[view] ?? defaultLabels[view]

const itemClass = cn(
  buttonVariants({ hierarchy: 'secondary-gray', size: 'sm' }),
  'not-first:border-l-0 data-[state=on]:bg-gray-warm-100 data-[state=on]:text-gray-warm-900'
)

const modelValue = computed({
  get: () => ctx.view.value,
  set: (v) => {
    if (v) ctx.setView(v as SchedulerView)
  }
})
</script>

<template>
  <div data-slot="scheduler-view-switcher" :class="cn('inline-flex', props.class)">
    <ToggleGroup v-model="modelValue" type="single" :aria-label="props.ariaLabel">
      <ToggleGroupItem v-for="v in ctx.allowedViews.value" :key="v" :value="v" :class="itemClass">
        <Icon
          :name="VIEW_ICONS[v]"
          size="sm"
          stroke-color=""
          class="hidden sm:block"
          aria-hidden="true"
        />
        {{ labelFor(v) }}
      </ToggleGroupItem>
    </ToggleGroup>
  </div>
</template>

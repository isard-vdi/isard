<script lang="ts" setup>
import { computed } from 'vue'
import { Icon } from '@/components/icon'
import { cn } from '@/lib/utils'
import { injectSchedulerContext } from './context'
import { minutesFromDayTop } from './helpers'

interface Props {
  date: Date
  /** The day of the lane; `date` is already the next one at its end. */
  day: Date
  /** Nothing can start at that time. */
  locked?: boolean
  /** What a click does at that time. */
  label?: string
}

const props = defineProps<Props>()
const ctx = injectSchedulerContext()

const minutes = computed(() => minutesFromDayTop(props.date, props.day, ctx.hourRange.value[0]))
const top = computed(() => {
  const [from, to] = ctx.hourRange.value
  return `${(minutes.value / ((to - from) * 60)) * 100}%`
})
const background = computed(() => (props.locked ? 'bg-gray-warm-600' : 'bg-brand-700'))
</script>

<template>
  <div
    data-slot="scheduler-time-guide"
    aria-hidden="true"
    :data-locked="locked || undefined"
    class="pointer-events-none absolute inset-x-1 h-0.5"
    :style="{ top }"
  >
    <!-- Behind the events, unlike the label: it would cross out their text. -->
    <div :class="cn('absolute inset-0 z-[9]', background)" />
    <div class="@container absolute inset-x-0 top-0 z-40">
      <!-- At the first hour the header would cover the upper half of a centred label. -->
      <span
        :class="
          cn(
            'absolute left-0 top-0 flex max-w-full items-center gap-1 whitespace-nowrap rounded-sm px-1 text-xs font-semibold text-base-white',
            background,
            minutes > 0 && '-translate-y-1/2'
          )
        "
      >
        <Icon v-if="locked" name="lock-01" size="xs" stroke-color="base-white" />
        {{ ctx.formatTime(date) }}
        <template v-if="label && !locked">
          <Icon name="plus" size="xs" stroke-color="base-white" class="shrink-0" />
          <!-- A narrow column, as in the week view, has room for the icon only. -->
          <span class="hidden truncate @min-[10.5rem]:inline">{{ label }}</span>
        </template>
      </span>
    </div>
  </div>
</template>

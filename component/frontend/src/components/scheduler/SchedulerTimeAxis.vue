<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { computed } from 'vue'
import { cn } from '@/lib/utils'
import { injectSchedulerContext } from './context'

const props = defineProps<{ class?: HTMLAttributes['class'] }>()
const ctx = injectSchedulerContext()

const hours = computed(() => {
  const [from, to] = ctx.hourRange.value
  return Array.from({ length: to - from }, (_, i) => from + i)
})
</script>

<template>
  <div
    data-slot="scheduler-time-axis"
    :class="cn('flex flex-col text-xs text-gray-warm-500 select-none', props.class)"
    aria-hidden="true"
  >
    <div
      v-for="h in hours"
      :key="h"
      data-slot="scheduler-time-axis-cell"
      class="min-h-10 flex-1 pr-1 text-right border-t border-gray-warm-100 first:border-t-0 leading-none pt-1"
    >
      {{ ctx.formatHour(h) }}
    </div>
  </div>
</template>

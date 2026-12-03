<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { cn } from '@/lib/utils'
import type { SchedulerSplit } from './types'

interface Props {
  split: SchedulerSplit
  class?: HTMLAttributes['class']
}
const props = defineProps<Props>()
</script>

<template>
  <div
    data-slot="scheduler-split-header"
    :data-variant="split.variant ?? 'default'"
    :class="
      cn(
        'text-xs font-medium px-1 py-0.5 truncate',
        'text-gray-warm-700',
        split.variant === 'accent' && 'text-brand-700',
        split.variant === 'muted' && 'text-gray-warm-500',
        props.class
      )
    "
  >
    <slot :split="split">{{ split.label }}</slot>
  </div>
</template>

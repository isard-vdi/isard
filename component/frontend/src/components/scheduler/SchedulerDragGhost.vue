<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { computed } from 'vue'
import { cn } from '@/lib/utils'
import { injectSchedulerContext } from './context'

const props = defineProps<{ class?: HTMLAttributes['class'] }>()
const ctx = injectSchedulerContext()

const label = computed(() => {
  if (!ctx.dragRange.value) return ''
  return `${ctx.formatTime(ctx.dragRange.value.start)} – ${ctx.formatTime(ctx.dragRange.value.end)}`
})
</script>

<template>
  <div
    v-if="ctx.dragRange.value"
    data-slot="scheduler-drag-ghost"
    role="status"
    aria-live="polite"
    :class="
      cn(
        'pointer-events-none rounded-md border border-brand-700 bg-brand-100/50 text-brand-700 text-xs px-1 py-0.5',
        props.class
      )
    "
  >
    {{ label }}
  </div>
</template>

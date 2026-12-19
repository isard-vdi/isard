<script lang="ts" setup>
import { computed } from 'vue'
import { injectSchedulerContext } from './context'
import { isSameDay, minutesFromDayTop } from './helpers'

const props = defineProps<{ day: Date }>()
const ctx = injectSchedulerContext()

const top = computed(() => {
  if (!isSameDay(ctx.now.value, props.day)) return undefined
  const [from, to] = ctx.hourRange.value
  const total = (to - from) * 60
  const minutes = minutesFromDayTop(ctx.now.value, props.day, from)
  return minutes < 0 || minutes > total ? undefined : `${(minutes / total) * 100}%`
})
</script>

<template>
  <div
    v-if="top !== undefined"
    data-slot="scheduler-now-indicator"
    aria-hidden="true"
    class="pointer-events-none absolute inset-x-0 z-[5] h-0.5 bg-error-600 shadow-[0_0_0_1.5px_var(--base-white,white)]"
    :style="{ top }"
  >
    <!-- Outside the column: unlike the hover guide it is always there, and would hide the events. -->
    <span
      class="absolute right-full top-1/2 -translate-y-1/2 whitespace-nowrap rounded-sm bg-error-600 px-1 text-xs font-semibold text-base-white ring-[1.5px] ring-base-white"
      >{{ ctx.formatTime(ctx.now.value) }}</span
    >
  </div>
</template>

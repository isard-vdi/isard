<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { cn } from '@/lib/utils'
import SchedulerPrevButton from './SchedulerPrevButton.vue'
import SchedulerNextButton from './SchedulerNextButton.vue'
import SchedulerTodayButton from './SchedulerTodayButton.vue'
import SchedulerHeading from './SchedulerHeading.vue'
import SchedulerViewSwitcher from './SchedulerViewSwitcher.vue'

const props = defineProps<{ class?: HTMLAttributes['class'] }>()
</script>

<template>
  <div
    data-slot="scheduler-toolbar"
    :class="cn('flex items-center justify-between gap-4 px-2 py-2', props.class)"
  >
    <div class="flex items-center gap-2">
      <SchedulerPrevButton />
      <SchedulerTodayButton />
      <SchedulerNextButton />
      <SchedulerHeading class="ml-2" />
    </div>
    <SchedulerViewSwitcher />
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { cn } from '@/lib/utils'

import { Icon } from '@/components/icon'
import type { Viewer } from '.'

const props = withDefaults(
  defineProps<{
    viewer: Viewer
    dense?: boolean
  }>(),
  { dense: false }
)

// Decorative: the host button carries the reason in its accessible name. It needs
// `relative overflow-hidden` so the left corners follow the button's.
const isError = computed(() => props.viewer.tone === 'error')
</script>

<template>
  <span
    aria-hidden="true"
    data-testid="viewer-status-flag"
    :class="
      cn(
        'absolute inset-y-0 left-0 flex items-center justify-center',
        props.dense
          ? 'w-[27px] [border-radius:0_6px_6px_0/0_50%_50%_0]'
          : 'w-[34px] [border-radius:0_8px_8px_0/0_50%_50%_0]',
        isError ? 'bg-error-600/50' : 'bg-warning-600/50'
      )
    "
  >
    <span
      :class="
        cn(
          'absolute inset-y-0 left-0 [border-radius:inherit]',
          props.dense ? 'right-1' : 'right-[5px]',
          isError ? 'bg-error-600' : 'bg-warning-600'
        )
      "
    />
    <!-- White does not read on the yellow (1.5:1), so its icon takes the button's blue. -->
    <Icon
      :name="isError ? 'alert-circle' : 'alert-triangle'"
      :size="props.dense ? 'sm' : 'md'"
      :stroke-color="isError ? 'base-white' : 'brand-700'"
      :class="cn('relative', props.dense ? 'mr-1' : 'mr-[5px] h-[18px] w-[18px]')"
    />
  </span>
</template>

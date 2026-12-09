<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { cn } from '@/lib/utils'

import type { Viewer } from '.'

const props = withDefaults(
  defineProps<{
    viewer: Viewer
    // 'button' sits on the viewer button, whose colour says if it can be pressed;
    // 'menu' sits on the white dropdown, so it always uses the same bar.
    surface?: 'button' | 'menu'
    dense?: boolean
  }>(),
  { surface: 'button', dense: false }
)

const COMPLETE_MS = 300

const width = ref(props.viewer.progress)
// Kept while the bar runs to the end: the viewer has stopped loading by then.
const pressable = ref(!props.viewer.loading)
let completeTimer: ReturnType<typeof setTimeout> | undefined

// When the check ends the bar runs to the end before going away, while the
// button fades to its active colour.
watch(
  () => props.viewer.progress,
  (next, previous) => {
    clearTimeout(completeTimer)
    if (next === undefined && previous !== undefined) {
      width.value = 100
      completeTimer = setTimeout(() => {
        width.value = undefined
      }, COMPLETE_MS)
      return
    }
    width.value = next
    if (next !== undefined) pressable.value = !props.viewer.loading
  }
)

onBeforeUnmount(() => clearTimeout(completeTimer))

// The bar is only for progress: an error drops it at once and shows in the flag,
// and so does a desktop shutting down, whose check will not run to the end.
const isError = computed(() => props.viewer.tone === 'error' || props.viewer.tone === 'info')
// A button that can be pressed during the check stays blue, so its bar is light:
// bright enough against the blue (3.7:1) and its track (6.6:1), without reading
// as a bite out of the button on a white page. brand-500 is not a Tailwind colour.
const inverted = computed(() => props.surface === 'button' && pressable.value)
</script>

<template>
  <!-- Decorative: the host button carries the step in its accessible name. It
       needs `relative isolate overflow-hidden` so the corners clip the bar. -->
  <span
    v-if="!isError && width !== undefined"
    aria-hidden="true"
    data-testid="viewer-fill-track"
    :class="
      cn(
        'absolute inset-x-0 bottom-0 -z-10',
        props.dense && !inverted ? 'h-[3px]' : 'h-1',
        inverted ? 'bg-brand-900' : 'bg-gray-warm-300'
      )
    "
  >
    <span
      data-testid="viewer-fill-bar"
      :class="
        cn(
          'absolute inset-y-0 left-0 overflow-hidden motion-safe:transition-[width] motion-safe:duration-300',
          inverted ? 'bg-[var(--brand-500)]' : 'bg-brand-700'
        )
      "
      :style="{ width: `${width}%` }"
    >
      <!-- A soft glint along the filled part: the check is still running. -->
      <span
        data-testid="viewer-fill-sheen"
        class="absolute inset-y-0 left-0 w-1/2 min-w-6 animate-viewer-sheen bg-linear-to-r/srgb from-transparent via-[var(--brand-300)] to-transparent opacity-55 motion-reduce:hidden"
      />
    </span>
  </span>
</template>

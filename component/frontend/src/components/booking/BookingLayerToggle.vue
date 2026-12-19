<script setup lang="ts">
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'

interface Props {
  pressed: boolean
  icon: string
  /** Classes of the cards the layer shows in the calendar, so that the button reads as their legend. */
  cardClass: string
}

const { pressed, icon, cardClass } = defineProps<Props>()
</script>

<template>
  <!-- The thick edge stays when off, so that toggling does not move the toolbar. -->
  <Button
    hierarchy="secondary-gray"
    size="sm"
    :icon="pressed ? icon : 'eye-off'"
    icon-size="sm"
    :aria-pressed="pressed"
    :class="
      cn(
        'border-l-4',
        pressed ? ['border-current/25', cardClass] : 'border-l-gray-warm-300 text-gray-warm-600'
      )
    "
  >
    <slot />
  </Button>
</template>

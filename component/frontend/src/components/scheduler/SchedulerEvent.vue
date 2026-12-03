<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { computed } from 'vue'
import { type VariantProps, cva } from 'class-variance-authority'
import { cn } from '@/lib/utils'
import { injectSchedulerContext } from './context'
import type { SchedulerEvent as TEvent } from './types'

const eventVariants = cva(
  'rounded-md px-2 py-1 text-sm font-medium cursor-pointer transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-1',
  {
    variants: {
      variant: {
        default: 'bg-brand-700 text-base-white hover:bg-brand-800 focus-visible:ring-brand-700',
        success:
          'bg-success-800 text-base-white hover:bg-success-900 focus-visible:ring-success-700',
        warning:
          'bg-warning-700 text-gray-warm-900 hover:bg-warning-800 focus-visible:ring-warning-700',
        destructive: 'bg-error-600 text-base-white hover:bg-error-700 focus-visible:ring-error-600',
        muted:
          'bg-gray-warm-200 text-gray-warm-700 hover:bg-gray-warm-300 focus-visible:ring-gray-warm-400'
      }
    },
    defaultVariants: { variant: 'default' }
  }
)

type EventVariants = VariantProps<typeof eventVariants>

interface Props {
  event: TEvent
  class?: HTMLAttributes['class']
}

const props = defineProps<Props>()
const ctx = injectSchedulerContext()

const variant = computed<EventVariants['variant']>(() => props.event.variant ?? 'default')

const startDate = computed(() =>
  props.event.start instanceof Date ? props.event.start : new Date(props.event.start)
)
const endDate = computed(() =>
  props.event.end instanceof Date ? props.event.end : new Date(props.event.end)
)

const ariaLabel = computed(
  () => `${props.event.title}, ${ctx.formatEventRange(startDate.value, endDate.value)}`
)

function onActivate(e: MouseEvent | KeyboardEvent) {
  if (props.event.background) return
  e.stopPropagation()
  ctx.emitEventClick(props.event, e as MouseEvent)
}
</script>

<template>
  <div
    data-slot="scheduler-event"
    :data-variant="variant"
    :data-background="event.background || undefined"
    :role="event.background ? undefined : 'button'"
    :tabindex="event.background ? undefined : 0"
    :aria-label="event.background ? undefined : ariaLabel"
    :class="
      cn(
        eventVariants({ variant }),
        props.class,
        event.background && 'pointer-events-none',
        props.event.class
      )
    "
    @click="onActivate"
    @keydown.enter.prevent="onActivate"
    @keydown.space.prevent="onActivate"
  >
    <slot :event="event" :view="ctx.view.value">
      <div class="truncate font-semibold">{{ event.title }}</div>
      <div class="text-xs opacity-90">
        {{ ctx.formatEventRange(startDate, endDate) }}
      </div>
    </slot>
  </div>
</template>

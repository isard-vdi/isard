<script lang="ts" setup>
import { useId, useTemplateRef } from 'vue'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { injectSchedulerContext } from './context'
import SchedulerEvent from './SchedulerEvent.vue'
import type { SchedulerEvent as TEvent } from './types'

const { day, events, label } = defineProps<{
  day: Date
  /** All the events of the day, not only the ones its cell leaves out. */
  events: TEvent[]
  label: string
}>()

const ctx = injectSchedulerContext()
const titleId = useId()
const title = useTemplateRef<HTMLElement>('title')
const trigger = useTemplateRef<HTMLButtonElement>('trigger')

// The title, not the first card: a focused card would open its tooltip.
function focusTitle(e: Event) {
  e.preventDefault()
  title.value?.focus()
}

// A dialog opened by a card closes the list, and gives the focus back to whatever had it before.
const focusTrigger = () => trigger.value?.focus()
</script>

<template>
  <Popover>
    <PopoverTrigger as-child>
      <button
        ref="trigger"
        type="button"
        data-slot="scheduler-month-more"
        :aria-label="`${label}, ${ctx.formatFullDay(day)}`"
        class="self-start rounded-sm px-1 text-xs font-medium text-gray-warm-700 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-700"
        @click.stop
      >
        {{ label }}
      </button>
    </PopoverTrigger>
    <PopoverContent
      data-slot="scheduler-month-day-events"
      :aria-labelledby="titleId"
      :collision-padding="8"
      class="flex max-h-(--reka-popover-content-available-height) flex-col gap-2 border-gray-warm-300 bg-base-white p-3"
      @open-auto-focus="focusTitle"
    >
      <p
        :id="titleId"
        ref="title"
        tabindex="-1"
        class="text-sm font-semibold text-gray-warm-900 outline-hidden"
      >
        {{ ctx.formatFullDay(day) }}
      </p>
      <!-- The padding leaves room for the focus ring of the cards. -->
      <div
        class="-m-1 flex max-h-80 flex-col gap-1 overflow-y-auto p-1"
        @click.capture="focusTrigger"
        @keydown.enter.capture="focusTrigger"
        @keydown.space.capture="focusTrigger"
      >
        <SchedulerEvent
          v-for="event in events"
          :key="event.id"
          :event="event"
          class="relative !block w-full shrink-0 text-xs"
        >
          <template v-if="$slots.event" #default="slotProps">
            <slot name="event" v-bind="slotProps" />
          </template>
        </SchedulerEvent>
      </div>
    </PopoverContent>
  </Popover>
</template>

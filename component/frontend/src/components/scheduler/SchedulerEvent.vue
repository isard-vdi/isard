<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { computed, onBeforeUnmount, ref } from 'vue'
import { type VariantProps, cva } from 'class-variance-authority'
import { cn } from '@/lib/utils'
import { Icon } from '@/components/icon'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuTrigger
} from '@/components/ui/context-menu'
import { useIsTextTruncated } from '@/composables/useIsTextTruncated'
import { injectSchedulerContext } from './context'
import type { SchedulerChangeKind, SchedulerEdge, SchedulerEvent as TEvent } from './types'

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
  /** The part of the event drawn in a day column; absent where the view has no time axis. */
  segment?: { start: Date; end: Date }
  class?: HTMLAttributes['class']
}

// The tooltip root renders no element of its own, so the card takes the parent's style and class.
defineOptions({ inheritAttrs: false })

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

/** Percentage of the card that falls before the fade's time. */
const faded = computed(() => {
  const { event, segment } = props
  if (!event.fade || !segment) return 0
  const start = segment.start.getTime()
  const length = segment.end.getTime() - start
  const share = length > 0 ? (event.fade.until.getTime() - start) / length : 0
  return Math.min(Math.max(share, 0), 1) * 100
})

const cardRef = ref<HTMLElement | null>(null)
const titleRef = ref<HTMLElement | null>(null)
// The title is cut by its ellipsis; a short card cuts the range below it by height.
const { isTruncated: isTitleCut } = useIsTextTruncated(titleRef, () => props.event.title)
const { isTruncated: isCardCut } = useIsTextTruncated(
  cardRef,
  () => [props.event.title, props.event.start, props.event.end],
  'y'
)
const showsTooltip = computed(
  () => !props.event.background && (isTitleCut.value || isCardCut.value)
)

const menu = computed(() => (props.event.background ? [] : (props.event.menu ?? [])))
const ownMenuOpen = ref(false)
function onMenuOpen(open: boolean) {
  ownMenuOpen.value = open
  ctx.menuOpen.value = open
}
// A card that goes away with its menu open, as when the events reload, must not leave it set.
onBeforeUnmount(() => {
  if (ownMenuOpen.value) ctx.menuOpen.value = false
})

const editable = computed(() => !!props.segment && !ctx.readonly.value && !props.event.background)
const movable = computed(() => editable.value && !!props.event.movable)
const dragging = computed(() => ctx.preview.value?.eventId === props.event.id)
const MIN_RESIZABLE_STEPS = 2

const handles = computed<SchedulerEdge[]>(() => {
  const segment = props.segment
  if (!editable.value || !segment) return []
  const shortest = MIN_RESIZABLE_STEPS * ctx.snapToMinutes.value * 60_000
  if (segment.end.getTime() - segment.start.getTime() < shortest) return []
  return (props.event.resizable ?? []).filter((edge) =>
    edge === 'start'
      ? segment.start.getTime() === startDate.value.getTime()
      : segment.end.getTime() === endDate.value.getTime()
  )
})

function onPointerDown(e: PointerEvent) {
  if (props.event.background) return
  e.stopPropagation()
  const edge = (e.target as HTMLElement).closest<HTMLElement>('[data-edge]')?.dataset.edge
  let kind: SchedulerChangeKind | null = movable.value ? 'move' : null
  if (edge === 'start') kind = 'resize-start'
  else if (edge === 'end') kind = 'resize-end'
  ctx.startEventDrag(props.event, kind, e)
}

function onActivate(e: MouseEvent | KeyboardEvent) {
  if (props.event.background) return
  e.stopPropagation()
  if (e instanceof MouseEvent && ctx.consumeEventClick()) return
  ctx.emitEventClick(props.event, e as MouseEvent)
}
</script>

<template>
  <Tooltip :disabled="ctx.interacting.value">
    <ContextMenu @update:open="onMenuOpen">
      <!--
        Off while a drag runs: a long press on touch would open it under the finger.
        The trigger forces pointer-events: auto, even when off. Cleared, the card takes them from
        its class again, so a background card lets them through. With a menu open no card takes
        them, the cards that take them on purpose neither: the first click only closes the menu,
        and the pointer shows the page's cursor till then.
      -->
      <ContextMenuTrigger
        as-child
        :disabled="!menu.length || ctx.interacting.value"
        :style="{ pointerEvents: ctx.menuOpen.value ? 'none' : '' }"
      >
        <TooltipTrigger as-child>
          <div
            ref="cardRef"
            v-bind="$attrs"
            data-slot="scheduler-event"
            :data-variant="variant"
            :data-background="event.background || undefined"
            :role="event.background ? undefined : 'button'"
            :tabindex="event.background ? undefined : 0"
            :aria-label="event.background ? undefined : ariaLabel"
            :data-dragging="dragging || undefined"
            :class="
              cn(
                eventVariants({ variant }),
                props.class,
                event.hoverIcon && 'group/event',
                (movable || handles.length) && 'group touch-none select-none',
                movable && 'cursor-grab',
                dragging && 'cursor-grabbing shadow-lg !z-30',
                event.background && 'pointer-events-none',
                props.event.class,
                faded === 100 && event.fade?.wholeClass
              )
            "
            @pointerdown="onPointerDown"
            @click="onActivate"
            @keydown.enter.prevent="onActivate"
            @keydown.space.prevent="onActivate"
          >
            <!-- The card's z-index keeps it between the card's background and the text. -->
            <div
              v-if="faded > 0"
              data-slot="scheduler-event-fade"
              aria-hidden="true"
              :class="cn('absolute inset-x-0 top-0 -z-10', event.fade?.class)"
              :style="{ height: `${faded}%` }"
            />
            <slot :event="event" :view="ctx.view.value">
              <!-- The negative margins make up for the padding, so the text stays put. -->
              <div
                data-slot="scheduler-event-text"
                :class="
                  faded > 0 &&
                  cn(
                    '-mx-1 w-fit max-w-[calc(100%+0.5rem)] rounded-sm px-1 pb-0.5',
                    event.fade?.textClass
                  )
                "
              >
                <div ref="titleRef" class="truncate font-semibold">{{ event.title }}</div>
                <div class="text-xs opacity-90">
                  {{ ctx.formatEventRange(startDate, endDate) }}
                </div>
              </div>
            </slot>
            <!-- It takes the card's own background, so it stays readable over the text of a short card. -->
            <span
              v-if="event.hoverIcon"
              data-slot="scheduler-event-hover-icon"
              aria-hidden="true"
              class="pointer-events-none absolute bottom-1 right-1 rounded-sm bg-inherit p-0.5 opacity-0 transition-opacity group-hover/event:opacity-100 group-focus-visible/event:opacity-100"
            >
              <Icon :name="event.hoverIcon" size="xs" stroke-color="" />
            </span>
            <span
              v-for="edge in handles"
              :key="edge"
              :data-edge="edge"
              aria-hidden="true"
              :class="
                cn(
                  'absolute inset-x-0 z-[1] h-2 cursor-ns-resize',
                  'after:absolute after:left-1/2 after:top-1/2 after:h-0.5 after:w-6 after:-translate-x-1/2 after:-translate-y-1/2 after:rounded-full after:bg-current after:opacity-0 group-hover:after:opacity-70',
                  edge === 'start' ? 'top-0' : 'bottom-0'
                )
              "
            />
          </div>
        </TooltipTrigger>
      </ContextMenuTrigger>
      <ContextMenuContent
        v-if="menu.length"
        data-slot="scheduler-event-menu"
        class="bg-white border border-gray-warm-300 rounded-lg"
      >
        <ContextMenuItem v-for="item in menu" :key="item.label" @select="item.onSelect()">
          {{ item.label }}
        </ContextMenuItem>
      </ContextMenuContent>
    </ContextMenu>
    <TooltipContent
      v-if="showsTooltip"
      :title="event.title"
      :subtitle="ctx.formatEventRange(startDate, endDate)"
    />
  </Tooltip>
</template>

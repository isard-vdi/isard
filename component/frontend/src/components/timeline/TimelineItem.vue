<script lang="ts" setup>
import { computed } from 'vue'
import { type VariantProps, cva } from 'class-variance-authority'
import { cn } from '@/lib/utils'
import { toDate } from '@/components/scheduler/helpers'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { injectTimelineContext } from './context'
import { itemPlacement } from './helpers'
import type { TimelineEdge, TimelineItem } from './types'
import { useItemDrag } from './useItemDrag'

const itemVariants = cva(
  'absolute h-10 rounded-md px-2.5 py-1 text-sm font-medium cursor-pointer select-none transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-1',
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

type ItemVariants = VariantProps<typeof itemVariants>

interface Props {
  item: TimelineItem
  top: number
}
const { item, top } = defineProps<Props>()
const ctx = injectTimelineContext()

const variant = computed<ItemVariants['variant']>(() => item.variant ?? 'default')

const range = computed(() => {
  const preview = ctx.preview.value
  if (preview?.itemId === item.id) return { start: preview.start, end: preview.end }
  return { start: toDate(item.start), end: toDate(item.end) }
})

const placement = computed(() =>
  itemPlacement(ctx.columns.value, ctx.config.value.columnWidth, range.value.start, range.value.end)
)

const rangeLabel = computed(() => {
  ctx.locale.value
  return ctx.formatRange(range.value.start, range.value.end)
})
const subtitle = computed(() => [rangeLabel.value, item.description].filter(Boolean).join(' · '))

const { dragging, onPointerDown, onPointerMove, onPointerUp, onPointerCancel, consumeClick } =
  useItemDrag(() => item)

const editable = computed(() => !ctx.readonly.value)
const movable = computed(() => editable.value && !!item.movable)
const MIN_RESIZABLE_WIDTH = 32

const handles = computed<TimelineEdge[]>(() => {
  if (!editable.value || !placement.value) return []
  if (placement.value.width < MIN_RESIZABLE_WIDTH) return []
  return (item.resizable ?? []).filter((edge) =>
    edge === 'start' ? !placement.value?.clippedStart : !placement.value?.clippedEnd
  )
})

function onActivate(e: MouseEvent | KeyboardEvent) {
  e.stopPropagation()
  if (e instanceof MouseEvent && consumeClick()) return
  ctx.emitItemClick(item, e)
}
</script>

<template>
  <Tooltip v-if="placement" :disabled="ctx.interacting.value">
    <TooltipTrigger as-child>
      <div
        data-slot="timeline-item"
        :data-item-id="item.id"
        :data-variant="variant"
        role="button"
        tabindex="0"
        :aria-label="`${item.title}, ${rangeLabel}`"
        :data-dragging="dragging || undefined"
        :class="
          cn(
            'group touch-none',
            itemVariants({ variant }),
            movable && 'cursor-grab',
            dragging && 'z-[4] cursor-grabbing shadow-lg',
            placement.clippedStart && 'rounded-l-none',
            placement.clippedEnd && 'rounded-r-none',
            item.class
          )
        "
        :style="{ left: `${placement.left}px`, width: `${placement.width}px`, top: `${top}px` }"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
        @pointerup="onPointerUp"
        @pointercancel="onPointerCancel"
        @click="onActivate"
        @keydown.enter.prevent="onActivate"
        @keydown.space.prevent="onActivate"
      >
        <div
          class="sticky left-[calc(var(--timeline-label-width)+0.625rem)] inline-block max-w-full overflow-hidden align-top"
        >
          <slot :item="item" :start="range.start" :end="range.end">
            <div class="truncate font-semibold">{{ item.title }}</div>
            <div class="truncate text-xs opacity-90">{{ subtitle }}</div>
          </slot>
        </div>
        <span
          v-for="edge in handles"
          :key="edge"
          :data-edge="edge"
          aria-hidden="true"
          :class="
            cn(
              'absolute inset-y-0 z-[1] w-2.5 cursor-ew-resize',
              'after:absolute after:inset-y-3 after:left-1 after:w-0.5 after:rounded-full after:bg-current after:opacity-0 group-hover:after:opacity-70',
              edge === 'start' ? 'left-0' : 'right-0'
            )
          "
        />
      </div>
    </TooltipTrigger>
    <TooltipContent :title="item.title" :subtitle="subtitle" />
  </Tooltip>
</template>

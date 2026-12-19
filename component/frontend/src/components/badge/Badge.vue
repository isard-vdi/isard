<script setup lang="ts">
import { cn } from '@/lib/utils'
import { computed, type HTMLAttributes } from 'vue'
import { Icon, type IconVariants } from '@/components/icon'

interface Color {
  class: HTMLAttributes['class']
  icon: string
}

const colors = {
  blue: {
    class: 'bg-info-100 text-info-800',
    icon: 'info-600'
  },
  red: {
    class: 'bg-error-100 text-error-800 border-error-200',
    icon: 'error-600'
  },
  lightred: {
    class: 'bg-error-50 text-error-800 border-error-200',
    icon: 'error-500'
  },
  violet: {
    class: 'bg-badges-violet-200 text-badges-violet-700',
    icon: ''
  },
  indigo: {
    class: 'bg-badges-indigo-200 text-badges-indigo-700',
    icon: ''
  },
  gray: {
    class: 'bg-gray-warm-100 text-gray-warm-800',
    icon: 'gray-600'
  },
  lightyellow: {
    class: 'bg-warning-50 text-warning-800 border-warning-200',
    icon: 'warning-500'
  },
  green: {
    class: 'bg-success-100 text-success-800',
    icon: 'success-600'
  },
  lightgreen: {
    class: 'bg-success-50 text-success-800 border-success-200',
    icon: 'success-500'
  },
  'viewer-blue': {
    class: 'bg-badges-viewer-blue text-brand-900',
    icon: ''
  },
  'viewer-violet': {
    class: 'bg-badges-viewer-violet text-badges-violet-900',
    icon: ''
  }
} satisfies Record<string, Color>

const shapes = {
  square: 'rounded-[6px] shadow-2xs drop-shadow-sm',
  pill: 'rounded-full border-2'
} satisfies Record<string, string>

interface Size {
  badge: string
  icon: NonNullable<IconVariants['size']>
  gap: string
}

const sizes = {
  sm: {
    badge: 'px-2 py-0.5 text-sm font-medium',
    icon: 'xs'
  },
  md: {
    badge: 'px-2 py-0.5 text-lg font-medium',
    icon: 'sm',
    gap: 'gap-1'
  },
  lg: {
    badge: 'px-3 py-0.5 text-xl font-medium',
    icon: 'md',
    gap: 'gap-1.5'
  }
} satisfies Record<string, Size>

const props = withDefaults(
  defineProps<{
    color: keyof typeof colors
    content: string
    shape: keyof typeof shapes
    icon?: string
    size?: keyof typeof sizes
    class?: HTMLAttributes['class']
    border?: boolean
    iconColor?: string
    /**
     * Reserves room for this text instead of `content`'s own width, so badges
     * stacked in a column can share the width of the longest one.
     */
    widthOf?: string
  }>(),
  {
    border: false,
    size: 'md',
    iconColor: undefined,
    widthOf: undefined
  }
)

const color = computed(() => colors[props.color] ?? colors.gray)
const size = computed(() => sizes[props.size] ?? sizes.md)
const shape = computed(() => shapes[props.shape] ?? shapes.square)
</script>

<template>
  <div
    :class="
      cn(
        `
      inline-flex
      items-center
      font-semibold
      transition-colors
      focus:outline-hidden focus:ring-2 focus:ring-ring focus:ring-offset-2
      `,
        size.badge,
        color.class,
        props.icon ? size.gap : '',
        shape,
        props.class
      )
    "
  >
    <!-- `leading` replaces the icon with any other mark, e.g. a status dot. -->
    <!-- The invisible copy sizes the badge; the real mark and text centre as one in it. -->
    <span v-if="props.widthOf" class="inline-grid gap-[inherit]">
      <span
        aria-hidden="true"
        class="invisible col-start-1 row-start-1 flex h-0 items-center gap-[inherit]"
      >
        <slot name="leading">
          <Icon
            v-if="props.icon"
            :name="props.icon"
            :size="size.icon"
            :stroke-color="props.iconColor ?? color.icon"
          />
        </slot>
        <span>{{ props.widthOf }}</span>
      </span>
      <span class="col-start-1 row-start-1 flex items-center justify-center gap-[inherit]">
        <slot name="leading">
          <Icon
            v-if="props.icon"
            :name="props.icon"
            :size="size.icon"
            :stroke-color="props.iconColor ?? color.icon"
          />
        </slot>
        <span>{{ props.content }}</span>
      </span>
    </span>
    <template v-else>
      <slot name="leading">
        <Icon
          v-if="props.icon"
          :name="props.icon"
          :size="size.icon"
          :stroke-color="props.iconColor ?? color.icon"
        />
      </slot>
      <span>{{ props.content }}</span>
    </template>
  </div>
</template>

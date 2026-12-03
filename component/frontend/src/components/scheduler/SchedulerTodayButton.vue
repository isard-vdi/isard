<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { reactiveOmit } from '@vueuse/core'
import { Primitive, useForwardProps, type PrimitiveProps } from 'reka-ui'
import { cn } from '@/lib/utils'
import { injectSchedulerContext } from './context'

const props = withDefaults(defineProps<PrimitiveProps & { class?: HTMLAttributes['class'] }>(), {
  as: 'button'
})
const ctx = injectSchedulerContext()
const delegatedProps = reactiveOmit(props, 'class')
const forwardedProps = useForwardProps(delegatedProps)
</script>

<template>
  <Primitive
    data-slot="scheduler-today-button"
    type="button"
    :class="
      cn(
        'inline-flex items-center justify-center h-8 px-3 rounded-md text-sm font-medium',
        'border border-gray-warm-300 bg-base-white text-gray-warm-700',
        'hover:bg-gray-warm-50',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-700',
        props.class
      )
    "
    v-bind="forwardedProps"
    @click="ctx.goToday()"
  >
    <slot>Today</slot>
  </Primitive>
</template>

<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { reactiveOmit } from '@vueuse/core'
import { Primitive, useForwardProps, type PrimitiveProps } from 'reka-ui'
import { ChevronLeft } from 'lucide-vue-next'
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
    data-slot="scheduler-prev-button"
    type="button"
    aria-label="Previous"
    :class="
      cn(
        'inline-flex items-center justify-center size-8 rounded-md',
        'text-gray-warm-700 hover:bg-gray-warm-100',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-700',
        props.class
      )
    "
    v-bind="forwardedProps"
    @click="ctx.goPrev()"
  >
    <slot>
      <ChevronLeft class="size-4" />
    </slot>
  </Primitive>
</template>

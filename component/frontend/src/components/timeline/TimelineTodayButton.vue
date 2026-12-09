<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { reactiveOmit } from '@vueuse/core'
import { Primitive, useForwardProps, type PrimitiveProps } from 'reka-ui'
import { cn } from '@/lib/utils'
import { buttonVariants } from '@/components/ui/button'
import { injectTimelineContext } from './context'

const props = withDefaults(defineProps<PrimitiveProps & { class?: HTMLAttributes['class'] }>(), {
  as: 'button',
  class: undefined
})
const ctx = injectTimelineContext()
const delegatedProps = reactiveOmit(props, 'class')
const forwardedProps = useForwardProps(delegatedProps)
</script>

<template>
  <Primitive
    data-slot="timeline-today-button"
    type="button"
    :class="cn(buttonVariants({ hierarchy: 'secondary-gray', size: 'sm' }), 'h-9', props.class)"
    v-bind="forwardedProps"
    @click="ctx.goToday()"
  >
    <slot>Today</slot>
  </Primitive>
</template>

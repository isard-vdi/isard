<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { reactiveOmit } from '@vueuse/core'
import { Primitive, useForwardProps, type PrimitiveProps } from 'reka-ui'
import { cn } from '@/lib/utils'
import { injectSchedulerContext } from './context'

const props = withDefaults(defineProps<PrimitiveProps & { class?: HTMLAttributes['class'] }>(), {
  as: 'h2'
})
const ctx = injectSchedulerContext()
const delegatedProps = reactiveOmit(props, 'class')
const forwardedProps = useForwardProps(delegatedProps)
</script>

<template>
  <Primitive
    data-slot="scheduler-heading"
    :class="cn('text-base font-semibold text-gray-warm-900', props.class)"
    v-bind="forwardedProps"
  >
    {{ ctx.headingValue.value }}
  </Primitive>
</template>

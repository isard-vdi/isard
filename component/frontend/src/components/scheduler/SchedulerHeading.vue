<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { reactiveOmit } from '@vueuse/core'
import { Primitive, useForwardProps, type AcceptableValue, type PrimitiveProps } from 'reka-ui'
import { cn } from '@/lib/utils'
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger
} from '@/components/ui/select'
import { injectSchedulerContext } from './context'
import { addMonths } from './helpers'

const props = withDefaults(defineProps<PrimitiveProps & { class?: HTMLAttributes['class'] }>(), {
  as: 'h2'
})
const ctx = injectSchedulerContext()
const delegatedProps = reactiveOmit(props, 'class')
const forwardedProps = useForwardProps(delegatedProps)
const { t } = useI18n()

const YEARS_AROUND_TODAY = 5

const anchorMonth = computed(() => ctx.anchor.value.getMonth())
const anchorYear = computed(() => ctx.anchor.value.getFullYear())

const monthNames = computed(() => {
  const format = new Intl.DateTimeFormat(ctx.locale.value, { month: 'long' })
  return Array.from({ length: 12 }, (_, month) => format.format(new Date(2000, month, 1)))
})

const years = computed(() => {
  const thisYear = new Date().getFullYear()
  const from = Math.min(thisYear - YEARS_AROUND_TODAY, anchorYear.value)
  const to = Math.max(thisYear + YEARS_AROUND_TODAY, anchorYear.value)
  return Array.from({ length: to - from + 1 }, (_, i) => from + i)
})

function goTo(year: number, month: number) {
  const months = (year - anchorYear.value) * 12 + (month - anchorMonth.value)
  if (months !== 0) ctx.setAnchor(addMonths(ctx.anchor.value, months))
}

function onMonthChange(value: AcceptableValue) {
  if (value == null) return
  goTo(anchorYear.value, Number(value))
}

function onYearChange(value: AcceptableValue) {
  if (value == null) return
  goTo(Number(value), anchorMonth.value)
}

const triggerClass = 'h-9 w-auto gap-1 px-3 font-semibold text-gray-warm-900'
</script>

<template>
  <div
    v-if="ctx.view.value === 'month'"
    data-slot="scheduler-heading"
    :class="cn('flex items-center gap-2', props.class)"
  >
    <Primitive class="sr-only" v-bind="forwardedProps">{{ ctx.headingValue.value }}</Primitive>
    <Select :model-value="String(anchorMonth)" @update:model-value="onMonthChange">
      <SelectTrigger :aria-label="t('components.scheduler.month')" :class="triggerClass">
        {{ monthNames[anchorMonth] }}
      </SelectTrigger>
      <SelectContent>
        <SelectGroup>
          <SelectItem v-for="(name, month) in monthNames" :key="month" :value="String(month)">
            {{ name }}
          </SelectItem>
        </SelectGroup>
      </SelectContent>
    </Select>
    <Select :model-value="String(anchorYear)" @update:model-value="onYearChange">
      <SelectTrigger :aria-label="t('components.scheduler.year')" :class="triggerClass">
        {{ anchorYear }}
      </SelectTrigger>
      <SelectContent>
        <SelectGroup>
          <SelectItem v-for="year in years" :key="year" :value="String(year)">
            {{ year }}
          </SelectItem>
        </SelectGroup>
      </SelectContent>
    </Select>
  </div>
  <Primitive
    v-else
    data-slot="scheduler-heading"
    :class="cn('text-base font-semibold text-gray-warm-900', props.class)"
    v-bind="forwardedProps"
  >
    {{ ctx.headingValue.value }}
  </Primitive>
</template>

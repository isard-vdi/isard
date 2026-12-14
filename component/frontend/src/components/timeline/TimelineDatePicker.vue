<script lang="ts" setup>
import type { HTMLAttributes } from 'vue'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { AcceptableValue } from 'reka-ui'
import { cn } from '@/lib/utils'
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger
} from '@/components/ui/select'
import { injectTimelineContext } from './context'
import { periodStart } from './helpers'

const { class: className } = defineProps<{ class?: HTMLAttributes['class'] }>()
const ctx = injectTimelineContext()
const { t } = useI18n()

const YEARS_AROUND_TODAY = 5

const day = computed(() => ctx.focusDate.value.getDate())
const month = computed(() => ctx.focusDate.value.getMonth())
const year = computed(() => ctx.focusDate.value.getFullYear())

const days = computed(() => new Date(year.value, month.value + 1, 0).getDate())

const monthNames = computed(() => {
  const format = new Intl.DateTimeFormat(ctx.locale.value, { month: 'long' })
  return Array.from({ length: 12 }, (_, m) => format.format(new Date(2000, m, 1)))
})

const years = computed(() => {
  const thisYear = new Date().getFullYear()
  const from = Math.min(thisYear - YEARS_AROUND_TODAY, year.value)
  const to = Math.max(thisYear + YEARS_AROUND_TODAY, year.value)
  return Array.from({ length: to - from + 1 }, (_, i) => from + i)
})

function goTo(targetYear: number, targetMonth: number, targetDay: number) {
  const last = new Date(targetYear, targetMonth + 1, 0).getDate()
  const date = new Date(targetYear, targetMonth, Math.min(targetDay, last))
  ctx.scrollToDate(periodStart(ctx.zoom.value, date))
}

const onDayChange = (value: AcceptableValue) => {
  if (value != null) goTo(year.value, month.value, Number(value))
}
const onMonthChange = (value: AcceptableValue) => {
  if (value != null) goTo(year.value, Number(value), day.value)
}
const onYearChange = (value: AcceptableValue) => {
  if (value != null) goTo(Number(value), month.value, day.value)
}

const triggerClass = 'h-9 w-auto gap-1 px-3 font-semibold text-gray-warm-900'
</script>

<template>
  <div data-slot="timeline-date-picker" :class="cn('flex items-center gap-2', className)">
    <Select
      v-if="ctx.zoom.value === 'hour'"
      :model-value="String(day)"
      @update:model-value="onDayChange"
    >
      <SelectTrigger :aria-label="t('components.timeline.day')" :class="triggerClass">
        {{ day }}
      </SelectTrigger>
      <SelectContent>
        <SelectGroup>
          <SelectItem v-for="d in days" :key="d" :value="String(d)">{{ d }}</SelectItem>
        </SelectGroup>
      </SelectContent>
    </Select>
    <Select
      v-if="ctx.zoom.value !== 'month'"
      :model-value="String(month)"
      @update:model-value="onMonthChange"
    >
      <SelectTrigger :aria-label="t('components.scheduler.month')" :class="triggerClass">
        {{ monthNames[month] }}
      </SelectTrigger>
      <SelectContent>
        <SelectGroup>
          <SelectItem v-for="(name, m) in monthNames" :key="m" :value="String(m)">
            {{ name }}
          </SelectItem>
        </SelectGroup>
      </SelectContent>
    </Select>
    <Select :model-value="String(year)" @update:model-value="onYearChange">
      <SelectTrigger :aria-label="t('components.scheduler.year')" :class="triggerClass">
        {{ year }}
      </SelectTrigger>
      <SelectContent>
        <SelectGroup>
          <SelectItem v-for="y in years" :key="y" :value="String(y)">{{ y }}</SelectItem>
        </SelectGroup>
      </SelectContent>
    </Select>
  </div>
</template>

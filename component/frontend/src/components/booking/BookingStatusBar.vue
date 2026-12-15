<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useNow } from '@vueuse/core'
import { Icon } from '@/components/icon'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { DesktopStatusEnum } from '@/gen/oas/apiv4/'
import type { BookingPriority } from '@/lib/booking/adapter'
import { durationParts, isUnlimitedItems, isUnlimitedTime } from '@/lib/booking/limits'
import { desktopBookingNotificationText } from '@/lib/desktops'

export interface NextBooking {
  needsBooking: boolean
  start?: string | null
  end?: string | null
}

interface Props {
  priority: BookingPriority
  nextBooking?: NextBooking | null
}

const { priority, nextBooking = null } = defineProps<Props>()

const { t, d } = useI18n()
const now = useNow({ interval: 60_000 })

const nextBookingText = computed(() => {
  if (!nextBooking?.needsBooking) return null
  if (!nextBooking.start || !nextBooking.end) {
    return t('components.desktops.desktop-card.notification-bar.no-next-booking')
  }
  return desktopBookingNotificationText(
    {
      needs_booking: true,
      next_booking_start: nextBooking.start,
      next_booking_end: nextBooking.end,
      status: DesktopStatusEnum.STARTED
    },
    t,
    d,
    now.value
  )
})

const formatDuration = (minutes: number) =>
  durationParts(minutes)
    .map(({ unit, count }) => t(`components.bookings.item.status-bar.${unit}`, { count }, count))
    .join(' ')

// Only the limits that are set. A maximum of 0 is one: it forbids booking.
const limits = computed(() => {
  const { forbidTime, maxTime, maxItems } = priority
  const shown: { key: string; icon: string; short: string; full: string }[] = []
  if (forbidTime > 0) {
    const time = formatDuration(forbidTime)
    shown.push({
      key: 'forbid-time',
      icon: 'clock-fast-forward',
      short: t('components.bookings.item.status-bar.short.forbid-time', { time }),
      full: t('components.bookings.item.status-bar.forbid-time', { time })
    })
  }
  if (!isUnlimitedTime(maxTime)) {
    const time = formatDuration(maxTime)
    shown.push({
      key: 'max-time',
      icon: 'hourglass-01',
      short: t('components.bookings.item.status-bar.short.max-time', { time }),
      full: t('components.bookings.item.status-bar.max-time', { time })
    })
  }
  if (!isUnlimitedItems(maxItems)) {
    shown.push({
      key: 'max-items',
      icon: 'calendar-check-01',
      short: t(
        'components.bookings.item.status-bar.short.max-items',
        { count: maxItems },
        maxItems
      ),
      full: t('components.bookings.item.status-bar.max-items', { count: maxItems }, maxItems)
    })
  }
  return shown
})
</script>

<template>
  <div id="statusbar" class="flex items-center flex-wrap gap-4 py-2">
    <span
      v-if="nextBookingText"
      data-slot="booking-status-next"
      class="inline-flex w-max max-w-full items-center gap-1.5 rounded-sm bg-warning-400/20 px-2 py-0.5 text-start text-sm font-semibold text-warning-800"
    >
      <Icon
        name="info-circle"
        stroke-color="warning-700"
        class="size-3.5 shrink-0"
        aria-hidden="true"
      />
      {{ nextBookingText }}
    </span>
    <TooltipProvider v-if="limits.length">
      <ul
        data-slot="booking-status-limits"
        class="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-gray-warm-600"
      >
        <li v-for="limit in limits" :key="limit.key">
          <Tooltip>
            <TooltipTrigger
              as="span"
              tabindex="0"
              class="flex cursor-default items-center gap-1.5 rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-700"
            >
              <Icon :name="limit.icon" size="sm" stroke-color="gray-warm-600" aria-hidden="true" />
              <span aria-hidden="true">{{ limit.short }}</span>
              <span class="sr-only">{{ limit.full }}</span>
            </TooltipTrigger>
            <TooltipContent :title="limit.full" />
          </Tooltip>
        </li>
      </ul>
    </TooltipProvider>
  </div>
</template>

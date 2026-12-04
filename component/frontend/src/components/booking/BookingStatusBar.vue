<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useNow } from '@vueuse/core'
import { Button } from '@/components/ui/button'
import { DesktopStatusEnum } from '@/gen/oas/apiv4/'
import type { BookingPriority } from '@/lib/booking/adapter'
import { desktopBookingNotificationText } from '@/lib/desktops'

export interface NextBooking {
  needsBooking: boolean
  start?: string | null
  end?: string | null
}

interface Props {
  priority: BookingPriority
  nextBooking?: NextBooking | null
  showAddBooking?: boolean
}

const { priority, nextBooking = null, showAddBooking = true } = defineProps<Props>()

const emit = defineEmits<{
  addBooking: []
}>()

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
</script>

<template>
  <div id="statusbar" class="flex items-center flex-wrap gap-4 py-2">
    <span
      v-if="nextBookingText"
      data-slot="booking-status-next"
      class="rounded-md bg-warning-100 px-2 py-0.5 text-sm text-warning-800"
    >
      {{ nextBookingText }}
    </span>
    <div
      data-slot="booking-status-limits"
      class="flex items-center gap-4 text-gray-warm-500 text-sm"
    >
      <span>
        <span class="hidden lg:inline"
          >{{ t('components.bookings.item.status-bar.forbid-time') }}:</span
        >
        {{ t('components.bookings.item.status-bar.minutes', { count: priority.forbidTime }) }}
      </span>
      <span>
        <span class="hidden lg:inline"
          >{{ t('components.bookings.item.status-bar.max-time') }}:</span
        >
        {{ t('components.bookings.item.status-bar.minutes', { count: priority.maxTime }) }}
      </span>
      <span>
        <span class="hidden lg:inline"
          >{{ t('components.bookings.item.status-bar.max-items') }}:</span
        >
        {{ priority.maxItems }}
      </span>
    </div>
    <div v-if="showAddBooking" class="ml-auto">
      <Button hierarchy="secondary-color" size="sm" @click="emit('addBooking')">
        {{ t('components.bookings.item.status-bar.buttons.add-booking') }}
      </Button>
    </div>
  </div>
</template>

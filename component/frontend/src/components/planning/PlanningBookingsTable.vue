<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { useI18n } from 'vue-i18n'

import { DataTable } from '@/components/data-table'
import type { HeaderCell } from '@/components/data-table/DataTable.vue'
import { SearchInput } from '@/components/page'
import type { PlanBooking } from '@/lib/planning/adapter'

const { bookings } = defineProps<{ bookings: PlanBooking[] }>()

const { t, locale } = useI18n()
const searchId = useId()
const search = ref('')

const label = (key: string) => t(`components.planning.bookings-table.${key}`)

const headers = computed<HeaderCell[]>(() => [
  { key: 'user', name: label('user'), sortable: true, width: 'minmax(var(--spacing-32), 1fr)' },
  {
    key: 'category',
    name: label('category'),
    sortable: true,
    width: 'minmax(var(--spacing-24), 1fr)'
  },
  { key: 'title', name: label('title'), sortable: true, width: 'minmax(var(--spacing-40), 2fr)' },
  { key: 'units', name: label('units'), sortable: true, width: 'max-content' },
  { key: 'start', name: label('start'), width: 'max-content' },
  { key: 'end', name: label('end'), width: 'max-content' }
])

const rows = computed(() => {
  const format = new Intl.DateTimeFormat(locale.value, { dateStyle: 'medium', timeStyle: 'short' })
  const query = search.value.trim().toLowerCase()
  return bookings
    .filter(
      (booking) =>
        !query ||
        [booking.user, booking.category, booking.title].some((value) =>
          value.toLowerCase().includes(query)
        )
    )
    .sort((a, b) => a.start.getTime() - b.start.getTime())
    .map((booking) => ({
      id: booking.id,
      user: booking.user,
      category: booking.category,
      title: booking.title,
      units: booking.units ?? '',
      start: format.format(booking.start),
      end: format.format(booking.end)
    }))
})
</script>

<template>
  <div data-slot="planning-bookings-table" class="flex flex-col gap-3">
    <SearchInput :id="searchId" v-model="search" :placeholder="label('search')" class="h-10" />
    <DataTable
      :headers="headers"
      :rows="rows"
      :page-size="Math.max(bookings.length, 1)"
      :is-clickable="false"
      density="compact"
    >
      <template #empty>{{ label('no-results') }}</template>
    </DataTable>
  </div>
</template>

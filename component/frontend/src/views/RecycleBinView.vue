<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { useQuery, useMutation } from '@tanstack/vue-query'
import { useRouter } from 'vue-router'
const router = useRouter()

import {
  getRecycleBinCutoffTimeOptions,
  getRecycleBinItemCountUserOptions,
  emptyRecycleBinMutation
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'

import { formatHoursToHumanReadable, formatBytes, formatRelativeTime } from '@/lib/utils'
import { describeErrorCode } from '@/lib/api-errors'
import {
  BULK_NAME_VISIBLE,
  getRecycleBinBulkDesktopNames,
  getRecycleBinItemIcon,
  getRecycleBinItemName
} from '@/lib/recycle-bin'
import { computed, ref, watch } from 'vue'

import { DataTable } from '@/components/data-table'
import { Button } from '@/components/ui/button'
import { FeaturedIconOutline } from '@/components/icon/featured-outline'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Icon } from '@/components/icon'
import { Skeleton } from '@/components/ui/skeleton'
import { BadgeInfo } from '@/components/badge/info'
import { DropdownButton } from '@/components/dropdown-button'
import { AvatarLabel } from '@/components/avatar-label'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { AlertModal } from '@/components/modal'
import { DeleteModal } from '@/components/recycle-bin'
import { RestoreModal } from '@/components/recycle-bin'
import { EmptyState, PageContainer, PageToolbar, SearchInput } from '@/components/page'

const { t, te, locale, d } = useI18n()

const {
  isPending: cutoffTimeIsPending,
  isError: cutoffTimeIsError,
  error: cutoffTimeError,
  data: cutoffTime
} = useQuery(getRecycleBinCutoffTimeOptions())

const showEmptyBinModal = ref(false)
const emptyBinError = ref<string | null>(null)

const { mutate: emptyBin, isPending: isEmptyingBin } = useMutation({
  ...emptyRecycleBinMutation(),
  onSuccess: () => {
    showEmptyBinModal.value = false
    emptyBinError.value = null
  },
  onError: (err: any) => {
    emptyBinError.value = describeErrorCode(
      err?.description_code,
      { t, te },
      'components.recycle-bin.empty-modal.errors'
    )
  }
})

const cutoffHours = computed(() => {
  const value = (cutoffTime.value as { recycle_bin_cutoff_time?: number | null } | undefined)
    ?.recycle_bin_cutoff_time
  if (value !== undefined) return value
  return cutoffTime.value as number | null | undefined
})

const isInfiniteCutoff = computed(() => cutoffHours.value === null)

const isImmediateCutoff = computed(() => cutoffHours.value === 0)

const finiteCutoffHours = computed(() =>
  typeof cutoffHours.value === 'number' && cutoffHours.value > 0 ? cutoffHours.value : undefined
)

const {
  isPending: itemsIsPending,
  isError: itemsIsError,
  error: itemsError,
  data: items
} = useQuery(getRecycleBinItemCountUserOptions())

const searchQuery = ref('')
const showDeleteModal = ref(false)
const showRestoreModal = ref(false)
const selectedEntry = ref<any>(null)

const headers = [
  {
    name: t('views.recycle-bin.columns.name'),
    key: 'item_name',
    sortable: true
  },
  {
    name: t('views.recycle-bin.columns.size'),
    key: 'size',
    sortable: true,
    width: 'minmax(var(--spacing-24), var(--spacing-32))'
  },
  {
    name: t('views.recycle-bin.columns.content'),
    key: 'content',
    sortable: false,
    width: 'minmax(var(--spacing-40), var(--spacing-64))'
  },
  {
    name: t('views.recycle-bin.columns.deleted-at'),
    key: 'last_time_sort',
    sortable: true,
    width: 'minmax(var(--spacing-40), var(--spacing-56))'
  },
  {
    name: t('views.recycle-bin.columns.deleted-by'),
    key: 'agent_name',
    sortable: true,
    width: 'minmax(var(--spacing-48), var(--spacing-96))'
  },
  {
    name: t('views.recycle-bin.columns.actions'),
    key: 'actions',
    sortable: false,
    width: 'minmax(var(--spacing-16), var(--spacing-24))'
  }
]

const handleRestore = (row: any) => {
  selectedEntry.value = row
  showRestoreModal.value = true
}

const handleRestoreSuccess = () => {
  showRestoreModal.value = false
  selectedEntry.value = null
}

const handleDelete = (row: any) => {
  selectedEntry.value = row
  showDeleteModal.value = true
}

const handleDeleteSuccess = () => {
  showDeleteModal.value = false
  selectedEntry.value = null
}

const handleOpenEmptyBinModal = () => {
  emptyBinError.value = null
  showEmptyBinModal.value = true
}

const handleConfirmEmptyBin = () => {
  emptyBinError.value = null
  emptyBin({})
}

const handleCloseEmptyBinModal = () => {
  if (!isEmptyingBin.value) {
    showEmptyBinModal.value = false
  }
}

const getRowTimestamp = (row: any): number => row?.last?.time ?? row?.accessed ?? 0

// sortable timestamp field and filter by search query
const enrichedItems = computed(() => {
  const rawEntries = items.value?.entries
  const baseItems = (Array.isArray(rawEntries) ? rawEntries : []).map((item: any) => ({
    ...item,
    item_name: getRecycleBinItemName(item, t),
    last_time_sort: getRowTimestamp(item)
  }))

  if (!searchQuery.value.trim()) return baseItems

  const query = searchQuery.value.toLowerCase()
  return baseItems.filter(
    (item: any) =>
      item.item_name?.toLowerCase().includes(query) ||
      item.desktop_names?.some((name: string) => name.toLowerCase().includes(query)) ||
      item.agent_name?.toLowerCase().includes(query) ||
      item.item_type?.toLowerCase().includes(query)
  )
})

const hasItems = computed(() => (items.value?.entries.length ?? 0) > 0)

const isSearching = computed(() => searchQuery.value.trim().length > 0)

// the bin can empty under the user (ws events, another tab), unmounting the
// search field while its query would still be filtering
watch(hasItems, (value) => {
  if (!value) searchQuery.value = ''
})

const goToEntry = (row: any) => {
  if (!row?.id) return
  router.push({ name: 'recycle-bin-entry', params: { recycleBinId: row.id } })
}

const RECYCLE_BIN_SEARCH_INPUT_ID = 'recycle-bin-search'
</script>

<template>
  <PageContainer>
    <Skeleton v-if="cutoffTimeIsPending" class="h-20 w-full" />

    <Alert v-else-if="cutoffTimeIsError" variant="destructive">
      <AlertTitle>{{ t('views.recycle-bin.error.title') }}</AlertTitle>
      <AlertDescription>{{
        t(cutoffTimeError?.description_code || 'error.generic')
      }}</AlertDescription>
    </Alert>

    <Alert v-else class="border-info-300 sm:flex items-center gap-3">
      <FeaturedIconOutline
        kind="outline"
        color="brand"
        size="md"
        class="shrink-0 hidden sm:block"
      />
      <div class="flex-1 space-y-1 text-left">
        <AlertTitle>{{ t('views.recycle-bin.alert.title') }}</AlertTitle>
        <AlertDescription v-if="isImmediateCutoff">
          {{ t('views.recycle-bin.alert.immediately') }}
        </AlertDescription>
        <AlertDescription v-else-if="isInfiniteCutoff">
          {{ t('views.recycle-bin.alert.infinite') }}
        </AlertDescription>
        <AlertDescription v-else-if="finiteCutoffHours !== undefined">
          {{
            t('views.recycle-bin.alert.empty-after', {
              time: formatHoursToHumanReadable(finiteCutoffHours, locale)
            })
          }}
        </AlertDescription>
        <AlertDescription v-else>...</AlertDescription>
      </div>
      <Button
        v-if="hasItems"
        hierarchy="destructive"
        icon="trash-01"
        @click="handleOpenEmptyBinModal"
      >
        {{ t('views.recycle-bin.empty-recycle-bin') }}
      </Button>
    </Alert>

    <PageToolbar v-if="hasItems">
      <template #search>
        <SearchInput
          :id="RECYCLE_BIN_SEARCH_INPUT_ID"
          v-model="searchQuery"
          :placeholder="t('views.recycle-bin.filters.search.placeholder')"
        />
      </template>
    </PageToolbar>

    <Alert v-if="emptyBinError" variant="destructive">
      <AlertTitle>{{ t('views.recycle-bin.error.title') }}</AlertTitle>
      <AlertDescription>{{ emptyBinError }}</AlertDescription>
    </Alert>

    <div v-if="itemsIsPending" class="space-y-2">
      <Skeleton class="h-10 w-full" />
      <Skeleton class="h-10 w-full" />
      <Skeleton class="h-10 w-full" />
    </div>

    <Alert v-else-if="itemsIsError" variant="destructive">
      <AlertTitle>{{ t('views.recycle-bin.error.title') }}</AlertTitle>
      <AlertDescription>{{
        t(itemsError?.description_code || 'views.recycle-bin.error.generic')
      }}</AlertDescription>
    </Alert>

    <EmptyState
      v-else-if="enrichedItems.length === 0"
      kind="recycle-bin"
      :variant="hasItems ? 'no-results' : 'first-run'"
      :searching="isSearching"
      @clear-search="searchQuery = ''"
    />

    <DataTable
      v-else
      :headers="headers"
      :rows="enrichedItems"
      :is-clickable="true"
      row-class="hover:bg-brand-100 rounded-lg"
      @row-click="goToEntry"
    >
      <template #cell-item_name="{ row }">
        <div class="flex items-center gap-2 my-4">
          <Icon :name="getRecycleBinItemIcon(row)" size="md" />
          <Tooltip v-if="getRecycleBinBulkDesktopNames(row).length > BULK_NAME_VISIBLE">
            <TooltipTrigger as-child>
              <span class="font-semibold">{{ row.item_name }}</span>
            </TooltipTrigger>
            <TooltipContent
              :title="
                t('views.recycle-bin.bulk-tooltip-title', {
                  count: getRecycleBinBulkDesktopNames(row).length
                })
              "
              :subtitle="getRecycleBinBulkDesktopNames(row).join(', ')"
            />
          </Tooltip>
          <span v-else class="font-semibold">{{ row.item_name }}</span>
        </div>
      </template>
      <template #cell-size="{ row }">
        {{ formatBytes(row.size) }}
      </template>
      <template #cell-last_time_sort="{ row }">
        <Tooltip v-if="getRowTimestamp(row)">
          <TooltipTrigger as-child>
            <span>
              {{ d(getRowTimestamp(row) * 1000, { dateStyle: 'short', timeStyle: 'medium' }) }}
            </span>
          </TooltipTrigger>
          <TooltipContent :title="formatRelativeTime(getRowTimestamp(row), locale)" />
        </Tooltip>
        <span v-else>—</span>
      </template>
      <template #cell-content="{ row }">
        <div class="flex gap-2">
          <BadgeInfo
            v-if="row.desktops"
            :icon="getRecycleBinItemIcon('desktop')"
            :content="row.desktops"
          />
          <BadgeInfo
            v-if="row.templates"
            :icon="getRecycleBinItemIcon('template')"
            :content="row.templates"
          />
          <BadgeInfo
            v-if="row.deployments"
            :icon="getRecycleBinItemIcon('deployment')"
            :content="row.deployments"
          />
        </div>
      </template>
      <template #cell-agent_name="{ row }">
        <AvatarLabel
          :src="row.agent_photo"
          :name="row.agent_name"
          size="sm"
          class="text-gray-warm-900"
        />
      </template>
      <template #cell-actions="{ row }">
        <span @click.stop @keydown.enter.stop @keydown.space.stop>
          <DropdownButton
            :menu-content="[
              {
                icon: 'refresh-ccw-05',
                text: t('views.recycle-bin.actions.restore'),
                onClick: () => handleRestore(row)
              },
              {
                icon: 'trash-03',
                text: t('views.recycle-bin.actions.delete-permanently'),
                onClick: () => handleDelete(row),
                danger: true
              }
            ]"
          />
        </span>
      </template>
    </DataTable>

    <DeleteModal
      v-model:open="showDeleteModal"
      :recycle-bin-id="selectedEntry?.id || ''"
      :item-name="selectedEntry?.item_name"
      :desktop-names="getRecycleBinBulkDesktopNames(selectedEntry)"
      :on-success="handleDeleteSuccess"
    />
  </PageContainer>

  <!-- Restore Modal -->
  <RestoreModal
    v-model:open="showRestoreModal"
    :recycle-bin-id="selectedEntry?.id || ''"
    :item-name="selectedEntry?.item_name"
    :desktop-names="getRecycleBinBulkDesktopNames(selectedEntry)"
    :on-success="handleRestoreSuccess"
  />
  <AlertModal
    :open="showEmptyBinModal"
    level="danger"
    size="md"
    :title="t('components.recycle-bin.empty-modal.title')"
    :loading="isEmptyingBin"
    @close="handleCloseEmptyBinModal"
  >
    <template #description>
      <div v-if="emptyBinError" class="mb-4">
        <Alert variant="destructive">
          <AlertTitle>{{ t('components.recycle-bin.empty-modal.error-title') }}</AlertTitle>
          <AlertDescription>{{ emptyBinError }}</AlertDescription>
        </Alert>
      </div>
      <p>{{ t('components.recycle-bin.empty-modal.description') }}</p>
    </template>

    <template #footer>
      <Button
        hierarchy="secondary-gray"
        :disabled="isEmptyingBin"
        class="w-2/7"
        @click="handleCloseEmptyBinModal"
      >
        {{ t('components.recycle-bin.empty-modal.cancel') }}
      </Button>
      <Button
        hierarchy="destructive"
        :icon="isEmptyingBin ? 'loading-02' : undefined"
        :icon-class="{ 'motion-safe:animate-[spin_2s_linear_infinite]': isEmptyingBin }"
        :loading="isEmptyingBin"
        :disabled="isEmptyingBin"
        class="w-3/7"
        @click="handleConfirmEmptyBin"
      >
        {{ t('components.recycle-bin.empty-modal.confirm') }}
      </Button>
    </template>
  </AlertModal>
</template>

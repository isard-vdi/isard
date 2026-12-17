<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import { copyToClipboard } from '@/lib/utils'

import { AvatarLabel } from '@/components/avatar-label'
import {
  ContextMenu,
  ContextMenuTrigger,
  ContextMenuContent,
  ContextMenuItem
} from '@/components/ui/context-menu'
import { DataTable } from '@/components/data-table'
import { Icon } from '@/components/icon'
import { TruncatedText } from '@/components/truncated-text'

const { t } = useI18n()

interface DependencyItem {
  id?: string
  kind?: string
  name?: string
  user?: string
}

interface Props {
  items: DependencyItem[]
  loading?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  loading: false
})

const ownedItems = computed(() => props.items.filter((item) => !!item.id))
const redactedCount = computed(() => props.items.length - ownedItems.value.length)

const base = 'components.templates.dependencies-table'

const headers = computed(() => [
  { name: t(`${base}.headers.kind`), key: 'kind', width: 'max-content', sortable: true },
  { name: t(`${base}.headers.name`), key: 'name', headerClass: 'w-full', sortable: true },
  {
    name: t(`${base}.headers.user`),
    key: 'user',
    width: 'minmax(var(--spacing-48), var(--spacing-80))',
    sortable: true
  }
])
</script>

<template>
  <div>
    <p
      v-if="ownedItems.length === 0"
      class="mt-4 flex items-center gap-3 rounded-lg border border-gray-warm-300 bg-gray-warm-50 p-4 text-sm font-medium text-gray-warm-900"
    >
      <Icon name="users-01" class="shrink-0" />
      {{ t(`${base}.not-yours`, { count: redactedCount }, redactedCount) }}
    </p>

    <DataTable
      v-else
      :headers="headers"
      :rows="ownedItems"
      :page-size="Math.max(ownedItems.length, 1)"
      class="mt-4"
      :loading="props.loading"
      :is-clickable="false"
    >
      <template #cell-kind="{ row }">
        <div class="w-full h-full flex items-center justify-start gap-4 p-2">
          <ContextMenu>
            <ContextMenuTrigger>
              <Icon v-if="row.kind === 'desktop'" name="monitor-02" />
              <Icon v-else-if="row.kind === 'template'" name="colors" />
              <Icon v-else-if="row.kind === 'deployment'" name="layout-alt-04" />
              <Icon v-else name="asterisk-02" />
            </ContextMenuTrigger>
            <ContextMenuContent class="bg-white border border-gray-warm-300 rounded-lg">
              <ContextMenuItem @click="copyToClipboard(row.id)">{{
                t(`${base}.copy-id`)
              }}</ContextMenuItem>
            </ContextMenuContent>
          </ContextMenu>

          <p class="text-sm font-medium text-gray-warm-900">
            {{ t(`domains.${row.kind}s`, 1) }}
          </p>
        </div>
      </template>

      <template #cell-name="{ row }">
        <TruncatedText :title="row.name" class="text-sm font-semibold text-gray-warm-900" />
      </template>

      <template #cell-user="{ row }">
        <div class="flex items-center gap-2 text-gray-warm-900">
          <AvatarLabel :src="row.user" :name="row.user" />
        </div>
      </template>
    </DataTable>

    <p
      v-if="ownedItems.length > 0 && redactedCount > 0"
      class="mt-3 text-sm font-medium text-gray-warm-700"
    >
      {{ t(`${base}.redacted`, { count: redactedCount }, redactedCount) }}
    </p>
  </div>
</template>

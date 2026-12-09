<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useMutation, useQuery } from '@tanstack/vue-query'

import {
  deleteMediaMutation,
  getMediaDesktopsOptions
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'

import { AvatarLabel } from '@/components/avatar-label'
import { DataTable } from '@/components/data-table'
import { FeaturedIconOutline } from '@/components/icon/featured-outline'
import { Icon } from '@/components/icon'
import { Modal } from '@/components/modal'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Spinner } from '@/components/ui/spinner'

interface Props {
  open: boolean
  mediaId: string
  mediaName: string
}

const props = defineProps<Props>()

const emit = defineEmits<{
  close: []
  deleted: []
  error: [error: unknown]
}>()

const { t } = useI18n()

const {
  data: desktopsData,
  isPending: desktopsIsPending,
  isError: desktopsIsError
} = useQuery(
  computed(() => ({
    ...getMediaDesktopsOptions({ path: { media_id: props.mediaId } }),
    gcTime: 0
  }))
)

const desktops = computed(() => desktopsData.value ?? [])

const { mutate: deleteMedia, isPending: deleteIsPending } = useMutation({
  ...deleteMediaMutation(),
  onSuccess: () => emit('deleted'),
  onError: (error) => emit('error', error)
})

const base = 'components.media.delete-modal'

const kindOf = (row: Record<string, unknown>) => (row.kind === 'template' ? 'template' : 'desktop')

const headers = computed(() => [
  { name: t(`${base}.headers.kind`), key: 'kind', width: 'max-content', sortable: true },
  { name: t(`${base}.headers.name`), key: 'name', headerClass: 'w-full', sortable: true },
  {
    name: t(`${base}.headers.user`),
    key: 'user_name',
    width: 'minmax(var(--spacing-48), var(--spacing-80))',
    sortable: true
  }
])
</script>

<template>
  <Modal
    :open="props.open"
    :size="desktops.length ? '3xl' : 'lg'"
    :title="t(`${base}.title`, { name: props.mediaName })"
    @close="emit('close')"
  >
    <div class="py-4">
      <div v-if="desktopsIsPending" class="w-full h-32 flex items-center justify-center">
        <Spinner />
      </div>

      <Alert v-else-if="desktopsIsError" variant="destructive">
        <FeaturedIconOutline kind="outline" color="error" />
        <AlertDescription>{{ t(`${base}.load-error`) }}</AlertDescription>
      </Alert>

      <p v-else-if="!desktops.length" class="text-sm text-gray-warm-600">
        {{ t(`${base}.empty`) }}
      </p>

      <template v-else>
        <Alert variant="destructive" class="mb-4">
          <FeaturedIconOutline kind="outline" color="error" />
          <AlertDescription>{{ t(`${base}.warning`) }}</AlertDescription>
        </Alert>

        <DataTable
          :headers="headers"
          :rows="desktops"
          :page-size="desktops.length"
          :loading="false"
          :is-clickable="false"
        >
          <template #cell-kind="{ row }">
            <div class="flex items-center gap-2 p-2">
              <Icon :name="kindOf(row) === 'template' ? 'colors' : 'monitor-02'" />
              <p class="text-sm font-medium text-gray-warm-900">
                {{ t(`domains.${kindOf(row)}s`, 1) }}
              </p>
            </div>
          </template>

          <template #cell-name="{ row }">
            <p class="text-sm font-semibold text-gray-warm-900 truncate">{{ row.name }}</p>
          </template>

          <template #cell-user_name="{ row }">
            <AvatarLabel src="" :name="row.user_name" class="text-gray-warm-900" />
          </template>
        </DataTable>
      </template>
    </div>

    <template #footer>
      <Button hierarchy="link-gray" @click="emit('close')">{{ t(`${base}.cancel`) }}</Button>

      <Button
        hierarchy="destructive"
        :disabled="desktopsIsPending || desktopsIsError || deleteIsPending"
        @click="deleteMedia({ path: { media_id: props.mediaId } })"
      >
        <Icon
          v-if="deleteIsPending"
          class="motion-safe:animate-[spin_2s_linear_infinite]"
          name="loading-02"
          stroke-color="currentColor"
        />
        {{ t(`${base}.confirm`) }}
      </Button>
    </template>
  </Modal>
</template>

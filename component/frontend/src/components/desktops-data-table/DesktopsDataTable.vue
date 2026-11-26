<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import type { ApiSchemasDomainsDesktopsUserDesktop } from '@/gen/oas/apiv4/'

import {
  desktopNeedsBooking,
  desktopActionsData,
  desktopHasMenuActions,
  desktopNotificationText
} from '@/lib/desktops'
import { copyToClipboard, formatRelativeTime } from '@/lib/utils'

import {
  DesktopCellImage,
  DesktopCellName,
  DesktopCellStatus,
  DesktopCellMainActionsButton
} from '.'
import { AvatarLabel } from '@/components/avatar-label'
import { Button } from '@/components/ui/button'
import { DataTable } from '@/components/data-table'
import { Progress } from '@/components/ui/progress'
import { TruncatedText } from '@/components/truncated-text'
import { DesktopCardHeaderActionsDropdownContent } from '@/components/desktop-card'
import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent
} from '@/components/ui/dropdown-menu'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { ViewerSelect } from '@/components/viewer-select'
import { rdpBypassAllowed, rdpViewerEntry } from '@/lib/rdpViewer'
import { useAuthStore } from '@/stores/auth'

interface Props {
  desktops: ApiSchemasDomainsDesktopsUserDesktop[]
  preferedViewers: Record<string, string>
  /** Add a column with the desktop's owner, for lists that mix users. */
  showUser?: boolean
  /** Adds a button to open the desktop to work on it, enabled where this holds. */
  canExpand?: (desktop: ApiSchemasDomainsDesktopsUserDesktop) => boolean
  stickyHeader?: boolean
  stickyFooter?: boolean
}

const { t, d, locale } = useI18n()

const authStore = useAuthStore()
const isAdmin = computed(() => authStore.user?.role_id === 'admin')

// The same rule as the cards: an RDP viewer is blocked for everybody while it is
// checked, and on an error for anybody who may not bypass it.
const tableViewer = (viewer: string, desktop: ApiSchemasDomainsDesktopsUserDesktop) =>
  rdpViewerEntry(
    viewer,
    desktop.ip,
    desktop.rdp,
    rdpBypassAllowed(authStore.user, desktop.category),
    t,
    isAdmin.value,
    desktop.status
  )

const props = withDefaults(defineProps<Props>(), {
  showUser: false,
  canExpand: undefined,
  stickyHeader: false,
  stickyFooter: false
})

const emit = defineEmits<{
  // --- Main actions ---
  desktopStart: [ApiSchemasDomainsDesktopsUserDesktop]
  desktopStop: [ApiSchemasDomainsDesktopsUserDesktop]
  desktopUpdateStatus: [ApiSchemasDomainsDesktopsUserDesktop]
  desktopAbortOperation: [ApiSchemasDomainsDesktopsUserDesktop]
  desktopFetchBooking: [ApiSchemasDomainsDesktopsUserDesktop]
  // desktop*: [ApiSchemasDomainsDesktopsUserDesktop]
  // --- Viewers ---
  openViewer: [{ dktp: ApiSchemasDomainsDesktopsUserDesktop; viewer: string }]
  expand: [ApiSchemasDomainsDesktopsUserDesktop]
  // --- Modals ---
  fetchNetworks: [ApiSchemasDomainsDesktopsUserDesktop]
  showNetworksModal: [ApiSchemasDomainsDesktopsUserDesktop]
  showInfoModal: [ApiSchemasDomainsDesktopsUserDesktop]
  showBastionModal: [ApiSchemasDomainsDesktopsUserDesktop]
  showDirectLinkModal: [ApiSchemasDomainsDesktopsUserDesktop]
  showDeleteModal: [ApiSchemasDomainsDesktopsUserDesktop]
  showRecreateModal: [ApiSchemasDomainsDesktopsUserDesktop]
  // show*Modal: [ApiSchemasDomainsDesktopsUserDesktop]
  // --- Redirects ---
  editDesktop: [ApiSchemasDomainsDesktopsUserDesktop]
  createTemplate: [ApiSchemasDomainsDesktopsUserDesktop]
  bookDesktop: [ApiSchemasDomainsDesktopsUserDesktop]
  showStorageModal: [ApiSchemasDomainsDesktopsUserDesktop]
  // goTo*: [ApiSchemasDomainsDesktopsUserDesktop]
}>()

const ACTION_SLOT_CLASS = 'flex min-h-9.5 w-full items-center'

// How many rows fit without turning the page into a long scroll. Read once,
// when the table is created
const SHORT_VIEWPORT_HEIGHT = 1080
const DEFAULT_PAGE_SIZE = window.innerHeight <= SHORT_VIEWPORT_HEIGHT ? 10 : 20

const asDesktop = (row: unknown) => row as ApiSchemasDomainsDesktopsUserDesktop

const USER_HEADER = {
  name: t('components.desktops.data-table.headers.user'),
  key: 'user_name',
  sortable: true,
  width: 'minmax(160px, 1fr)'
}

const headers = computed(() => [
  {
    name: '',
    key: 'image',
    width: 'min-content'
  },
  ...(props.showUser ? [USER_HEADER] : []),
  {
    name: t('components.desktops.data-table.headers.name'),
    key: 'name',
    sortable: true,
    width: 'minmax(128px, 1fr)'
  },
  {
    name: t('components.desktops.data-table.headers.description'),
    key: 'description',
    sortable: true,
    width: 'minmax(112px, 1fr)'
  },
  {
    name: t('components.desktops.data-table.headers.status'),
    key: 'status',
    sortable: true,
    width: 'minmax(112px, 0.9fr)'
  },
  {
    name: t('components.desktops.data-table.headers.accessed'),
    key: 'accessed',
    sortable: true,
    width: 'minmax(112px, max-content)'
  },
  {
    name: t('components.desktops.data-table.headers.actions'),
    key: 'mainActions',
    width: 'minmax(168px, max-content)'
  },
  {
    name: t('components.desktops.data-table.headers.viewers'),
    key: 'viewers',
    width: 'minmax(188px, max-content)'
  },
  {
    name: '',
    key: 'actions',
    width: 'min-content'
  }
])

const DESKTOPS_DEFAULT_SORT = { key: 'accessed', desc: true }
</script>

<template>
  <DataTable
    :headers="headers"
    :rows="props.desktops"
    :is-clickable="false"
    :page-size="DEFAULT_PAGE_SIZE"
    density="compact"
    cell-class="h-auto min-h-13"
    row-class="odd:bg-gray-warm-100/30 hover:bg-gray-warm-100"
    :default-sort="DESKTOPS_DEFAULT_SORT"
    :sticky-header="props.stickyHeader"
    :sticky-footer="props.stickyFooter"
  >
    <template #cell-image="{ row }">
      <DesktopCellImage
        v-for="desktop in [asDesktop(row)]"
        :key="desktop.id"
        size="sm"
        :desktop="desktop"
        @copy-to-clipboard="copyToClipboard"
      />
    </template>
    <template #cell-user_name="{ row }">
      <AvatarLabel :src="row.user_photo ?? ''" :name="row.user_name ?? ''" />
    </template>
    <template #cell-name="{ row }">
      <DesktopCellName
        v-for="desktop in [asDesktop(row)]"
        :key="desktop.id"
        dense
        :desktop-name="desktop.name"
        :notification-text="desktopNotificationText(desktop, t, d)"
      />
    </template>

    <template #cell-description="{ row }">
      <template v-for="desktop in [asDesktop(row)]" :key="desktop.id">
        <TruncatedText
          v-if="desktop.description"
          :title="desktop.description"
          class="text-xs text-gray-warm-600"
        />
      </template>
    </template>

    <template #cell-status="{ row }">
      <DesktopCellStatus v-for="desktop in [asDesktop(row)]" :key="desktop.id" :desktop="desktop" />
    </template>

    <template #cell-accessed="{ row }">
      <template v-for="desktop in [asDesktop(row)]" :key="desktop.id">
        <Tooltip v-if="desktop.accessed">
          <TooltipTrigger as-child>
            <span class="text-xs text-gray-warm-600 pr-6">
              {{ d(desktop.accessed * 1000, { dateStyle: 'short', timeStyle: 'medium' }) }}
            </span>
          </TooltipTrigger>
          <TooltipContent :title="formatRelativeTime(desktop.accessed, locale)" />
        </Tooltip>
        <span v-else class="text-xs text-gray-warm-600 pr-6">—</span>
      </template>
    </template>

    <template #cell-mainActions="{ row }">
      <div v-for="desktop in [asDesktop(row)]" :key="desktop.id" :class="ACTION_SLOT_CLASS">
        <div
          v-if="desktop.progress && desktop.progress.percentage !== undefined"
          class="select-none w-32"
        >
          <div class="flex justify-between text-xs mb-1">
            <span>{{ desktop.progress.size }}</span>
            <span>{{ desktop.progress.percentage }}%</span>
          </div>
          <Progress :model-value="desktop.progress.percentage" class="w-full"></Progress>
        </div>
        <DesktopCellMainActionsButton
          v-else
          :desktop="desktop"
          @desktop-start="emit('desktopStart', desktop)"
          @desktop-stop="emit('desktopStop', desktop)"
          @desktop-update-status="emit('desktopUpdateStatus', desktop)"
          @desktop-abort-operation="emit('desktopAbortOperation', desktop)"
          @desktop-fetch-booking="emit('desktopFetchBooking', desktop)"
          @show-delete-modal="emit('showDeleteModal', desktop)"
        />
      </div>
    </template>

    <template #cell-viewers="{ row }">
      <div v-for="desktop in [asDesktop(row)]" :key="desktop.id" :class="ACTION_SLOT_CLASS">
        <ViewerSelect
          v-show="desktopActionsData(desktop.status, desktopNeedsBooking(desktop)).viewers"
          :viewers="desktop.viewers?.map((viewer: string) => tableViewer(viewer, desktop))"
          :selected-viewer="props.preferedViewers[desktop.id]"
          button-size="sm"
          dense
          @open-viewer="
            (viewer) =>
              emit('openViewer', {
                dktp: desktop,
                viewer: viewer
              })
          "
        />
      </div>
    </template>

    <template #cell-actions="{ row }">
      <div
        v-for="desktop in [asDesktop(row)]"
        :key="desktop.id"
        class="flex flex-row items-center justify-end gap-1.5 w-full"
      >
        <Tooltip v-if="props.canExpand">
          <TooltipTrigger as-child>
            <!-- A disabled button gets no pointer events: the span keeps the tooltip. -->
            <span class="inline-flex">
              <Button
                hierarchy="secondary-gray"
                icon="maximize-02"
                icon-size="sm"
                class="size-8 p-0"
                :disabled="!props.canExpand(desktop)"
                :aria-label="t('components.desktops.desktop-card.actions.expand')"
                @click="emit('expand', desktop)"
              />
            </span>
          </TooltipTrigger>
          <TooltipContent
            :title="
              props.canExpand(desktop)
                ? t('components.desktops.desktop-card.actions.expand')
                : t('views.view-deployment.sections.viewer.empty.not-available')
            "
          />
        </Tooltip>

        <Tooltip>
          <TooltipTrigger as-child>
            <Button
              hierarchy="secondary-gray"
              icon="info-circle"
              icon-size="sm"
              class="size-8 p-0"
              :aria-label="t('components.desktops.desktop-card.actions.info')"
              @click="emit('showInfoModal', desktop)"
            />
          </TooltipTrigger>
          <TooltipContent :title="t('components.desktops.desktop-card.actions.info')" />
        </Tooltip>

        <Tooltip>
          <TooltipTrigger as-child>
            <Button
              hierarchy="secondary-gray"
              icon="modem-02"
              icon-size="sm"
              class="size-8 p-0"
              :aria-label="t('components.desktops.desktop-card.actions.networks')"
              @click="emit('showNetworksModal', desktop)"
            />
          </TooltipTrigger>
          <TooltipContent :title="t('components.desktops.desktop-card.actions.networks')" />
        </Tooltip>

        <Tooltip
          v-if="desktop.bastion_target?.http?.enabled || desktop.bastion_target?.ssh?.enabled"
        >
          <TooltipTrigger as-child>
            <Button
              hierarchy="secondary-gray"
              icon="globe-04"
              icon-size="sm"
              class="size-8 p-0"
              :aria-label="t('components.desktops.desktop-card.actions.bastion-access')"
              @click="emit('showBastionModal', desktop)"
            />
          </TooltipTrigger>
          <TooltipContent :title="t('components.desktops.desktop-card.actions.bastion-access')" />
        </Tooltip>

        <Tooltip v-if="desktopHasMenuActions(desktop)">
          <TooltipTrigger as-child>
            <span class="inline-flex">
              <DropdownMenu>
                <DropdownMenuTrigger as-child>
                  <Button
                    hierarchy="secondary-gray"
                    icon="dots-vertical"
                    icon-size="sm"
                    class="size-8 p-0"
                    :aria-label="t('common.actions.more')"
                  />
                </DropdownMenuTrigger>

                <DropdownMenuContent
                  class="bg-white border border-gray-warm-300 rounded-lg"
                  align="end"
                >
                  <DesktopCardHeaderActionsDropdownContent
                    :desktop="desktop"
                    @edit-desktop="emit('editDesktop', desktop)"
                    @show-delete-modal="emit('showDeleteModal', desktop)"
                    @show-direct-link-modal="emit('showDirectLinkModal', desktop)"
                    @show-recreate-modal="emit('showRecreateModal', desktop)"
                    @create-template="emit('createTemplate', desktop)"
                    @book-desktop="emit('bookDesktop', desktop)"
                    @show-storage-modal="emit('showStorageModal', desktop)"
                  />
                </DropdownMenuContent>
              </DropdownMenu>
            </span>
          </TooltipTrigger>
          <TooltipContent :title="t('common.actions.more')" />
        </Tooltip>
      </div>
    </template>
  </DataTable>
</template>

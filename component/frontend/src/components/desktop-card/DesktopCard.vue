<script setup lang="ts">
import { ref, computed, defineProps, defineEmits, withDefaults } from 'vue'
import { useI18n } from 'vue-i18n'

import type { ApiSchemasDomainsDesktopsUserDesktop } from '@/gen/oas/apiv4/'
import type { CardSize, OverlayKind } from '.'

import { copyToClipboard } from '@/lib/utils'
import { rdpBypassAllowed } from '@/lib/rdpViewer'
import { useAuthStore } from '@/stores/auth'
import {
  desktopActionsData,
  DesktopActionsEnum,
  desktopNotificationText,
  desktopHasReservables,
  desktopNeedsBooking as checkDesktopNeedsBooking
} from '@/lib/desktops'

import {
  DesktopCardBase,
  DesktopCardFooter,
  DesktopCardHeader,
  DesktopCardHeaderActions,
  DesktopCardNetworksOverlay,
  DesktopCardInfoOverlay,
  DesktopCardBastionOverlay,
  DesktopCardPreview,
  cardOverlayPaddingVariants,
  cardOverlayLabelVariants,
  cardSizes
} from '.'
import { Icon } from '@/components/icon'
import { Button } from '@/components/ui/button'
import { Tooltip, TooltipTrigger, TooltipContent } from '@/components/ui/tooltip'
import { ContextMenuContent, ContextMenuItem } from '@/components/ui/context-menu'

const { t, d } = useI18n()

const networksOverlayRef = ref<InstanceType<typeof DesktopCardNetworksOverlay> | null>(null)

const authStore = useAuthStore()
const rdpBypass = computed(() => rdpBypassAllowed(authStore.user, props.desktop.category))

interface Props {
  desktop: ApiSchemasDomainsDesktopsUserDesktop
  preferredViewer?: string
  blank?: boolean
  size?: CardSize
  fill?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  preferredViewer: undefined,
  blank: false,
  size: 'md',
  fill: false
})

const emit = defineEmits<{
  // --- Main actions ---
  desktopStart: []
  desktopStop: []
  desktopUpdateStatus: []
  desktopAbortOperation: []
  desktopFetchBooking: []
  // desktop*: []
  // --- Viewers ---
  openViewer: [viewer: string]
  // --- Modals ---
  fetchNetworks: []
  showNetworksModal: []
  showInfoModal: []
  showBastionModal: []
  showDirectLinkModal: []
  showDeleteModal: []
  showRecreateModal: []
  // show*Modal: []
  // --- Redirects ---
  editDesktop: []
  bookDesktop: []
  createTemplate: []
  showStorageModal: []
  // goTo*: []
}>()

const handleDesktopAction = (action: DesktopActionsEnum) => {
  // TODO: probably could just emit(action) directly, but typescript complains

  switch (action) {
    case DesktopActionsEnum.Stop:
      emit('desktopStop')
      break
    case DesktopActionsEnum.Start:
      emit('desktopStart')
      break
    case DesktopActionsEnum.Delete:
      emit('showDeleteModal')
      break
    case DesktopActionsEnum.AbortOperation:
      emit('desktopAbortOperation')
      break
    case DesktopActionsEnum.UpdateStatus:
      emit('desktopUpdateStatus')
      break
    case DesktopActionsEnum.FetchBooking:
      emit('desktopFetchBooking')
      break
  }
}

const desktopNeedsBooking = computed<boolean>(() => {
  return checkDesktopNeedsBooking(props.desktop)
})

const mainButtonData = computed(() => {
  return desktopActionsData(
    props.desktop.status,
    desktopNeedsBooking.value,
    false,
    props.desktop.type !== 'nonpersistent',
    desktopHasReservables(props.desktop)
  )
})

const notificationText = computed<string | null>(() => {
  return desktopNotificationText(props.desktop, t, d)
})

// From `md` down there is no room: open the modal instead. A model so the
// virtualized grid, which remounts cards, can keep it.
const requestedOverlay = defineModel<OverlayKind | null>('overlay', { default: null })

const opensModalDirectly = computed(() => cardSizes.indexOf(props.size) <= cardSizes.indexOf('md'))

const activeOverlay = computed(() => (opensModalDirectly.value ? null : requestedOverlay.value))

const toggleOverlay = (kind: OverlayKind) => {
  if (opensModalDirectly.value) {
    requestedOverlay.value = null
    if (kind === 'info') emit('showInfoModal')
    else if (kind === 'networks') emit('showNetworksModal')
    else emit('showBastionModal')
    return
  }
  requestedOverlay.value = requestedOverlay.value === kind ? null : kind
}

const desktopKind = computed(() => {
  if (props.desktop.tag) {
    return 'deployment'
  }

  return props.desktop.type as 'persistent' | 'nonpersistent'
})
</script>

<template>
  <DesktopCardBase
    v-bind="props"
    :show-overlay="activeOverlay !== null"
    :fill-overlay="activeOverlay === 'info'"
    :desktop-kind="desktopKind"
    :image-url="props.desktop.image?.url ?? ''"
  >
    <template #image>
      <DesktopCardPreview
        :desktop="desktop"
        :image-url="props.desktop.image?.url ?? ''"
        :size="props.size"
      />
    </template>

    <template #debug-options-content>
      <ContextMenuContent class="bg-white border border-gray-warm-300 rounded-lg">
        <ContextMenuItem @click="copyToClipboard(props.desktop.id)">{{
          t('components.desktops.desktop-card.debug-options.copy-id')
        }}</ContextMenuItem>
      </ContextMenuContent>
    </template>

    <template #header-actions>
      <slot name="header-actions" />
      <DesktopCardHeaderActions
        :desktop="desktop"
        :active-overlay="activeOverlay"
        @info-click="toggleOverlay('info')"
        @network-click="toggleOverlay('networks')"
        @bastion-click="toggleOverlay('bastion')"
        @edit-desktop="emit('editDesktop')"
        @show-delete-modal="emit('showDeleteModal')"
        @show-direct-link-modal="emit('showDirectLinkModal')"
        @show-recreate-modal="emit('showRecreateModal')"
        @create-template="emit('createTemplate')"
        @book-desktop="emit('bookDesktop')"
        @show-storage-modal="emit('showStorageModal')"
      />
    </template>

    <template #overlay>
      <DesktopCardInfoOverlay
        v-if="activeOverlay === 'info'"
        :desktop="desktop"
        @show-info-modal="emit('showInfoModal')"
      />

      <div
        v-else-if="activeOverlay === 'networks'"
        :class="cardOverlayPaddingVariants({ size: props.size })"
        class="text-base-white text-start"
      >
        <DesktopCardNetworksOverlay
          ref="networksOverlayRef"
          :desktop-id="desktop.id"
          :desktop-status="desktop.status"
          :desktop-ip="desktop.ip"
          :full-height="!(notificationText && desktop.description?.trim().length !== 0)"
          @show-networks-modal="emit('showNetworksModal')"
        />
        <div v-if="!networksOverlayRef?.hasOverflow" class="flex justify-end mt-1.5">
          <Tooltip>
            <TooltipTrigger as-child>
              <Button
                hierarchy="link-gray"
                size="sm"
                class="h-6! px-2! gap-1 bg-base-white/15 hover:bg-base-white/30 font-semibold text-base-white"
                :class="cardOverlayLabelVariants({ size: props.size })"
                @click="emit('showNetworksModal')"
              >
                {{ t('components.desktops.desktop-card.overlay.expand') }}
                <Icon name="expand-04" size="xs" stroke-color="base-white" />
              </Button>
            </TooltipTrigger>
            <TooltipContent :title="t('components.desktops.desktop-card.overlay.expand-tooltip')" />
          </Tooltip>
        </div>
      </div>

      <DesktopCardBastionOverlay
        v-else-if="activeOverlay === 'bastion'"
        :desktop="desktop"
        @show-bastion-modal="emit('showBastionModal')"
      />
    </template>

    <template #header>
      <DesktopCardHeader
        :notification-text="notificationText"
        :name="desktop.name"
        :description="desktop.description || ''"
        :hide-description="activeOverlay !== null"
        :hide-notification="activeOverlay !== null"
        :download-progress="
          desktop.progress && desktop.progress.percentage !== undefined
            ? desktop.progress
            : undefined
        "
      />
    </template>

    <template #footer>
      <DesktopCardFooter
        :main-button-data="mainButtonData"
        :desktop-status="desktop.status"
        :desktop-viewers="desktop.viewers"
        :preferred-viewer="preferredViewer"
        :desktop-ip="desktop.ip"
        :desktop-rdp="desktop.rdp"
        :rdp-bypass="rdpBypass"
        @main-button-click="handleDesktopAction(mainButtonData.actionButton!.action)"
        @open-viewer="(viewer) => emit('openViewer', viewer)"
      />
    </template>
  </DesktopCardBase>
</template>

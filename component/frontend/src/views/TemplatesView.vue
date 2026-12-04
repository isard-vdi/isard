<script setup lang="ts">
import { ref, computed } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { useQuery, useQueryClient, useMutation } from '@tanstack/vue-query'

import {
  getUserTemplatesOptions,
  getUserSharedTemplatesOptions,
  checkQuotaNewTemplateOptions,
  getUserDesktopsOptions,
  updateTemplateAllowedMutation,
  getTemplateAllowedQueryKey
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'

import { copyToClipboard } from '@/lib/utils'
import { QUOTA_STALE_TIME } from '@/lib/constants'
import { canCreateAnyDesktop } from '@/lib/quotas'
import { resolveDesktopKind } from '@/lib/desktops'
import { useOwnershipTab } from '@/composables/useOwnershipTab'
import { useUserStore } from '@/stores/user'

import { AvatarLabel } from '@/components/avatar-label'
import { Button } from '@/components/ui/button'
import {
  ContextMenu,
  ContextMenuTrigger,
  ContextMenuContent,
  ContextMenuItem
} from '@/components/ui/context-menu'
import { TemplateDataTable } from '@/components/data-table'
import { EmptyState, PageContainer, PageToolbar, SearchInput } from '@/components/page'
import {
  FilterTags,
  countFilterTags,
  emptyFilterTags,
  type FilterCategory
} from '@/components/filter-tags'
import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem
} from '@/components/ui/dropdown-menu'
import { Icon } from '@/components/icon'
import { AlertModal, QuotaExceededModal } from '@/components/modal'
import { AllowedModal, type AllowedSelection } from '@/components/modal/allowed'
import { TemplateDeleteModal } from '@/components/templates/template-delete-modal'
import { TemplateToDesktopModal } from '@/components/templates/template-to-desktop-modal'
import { TemplateToggleVisibilityModal } from '@/components/template-toggle-visibility'
import {
  TemplateStatusBadge,
  TemplateStatusImage,
  isTemplateNotReady,
  isTemplateVisible,
  templateProgressPercent,
  templateRowCellClass,
  templateStatus,
  withoutTemplatesBeingCreated
} from '@/components/template-status'
import Progress from '@/components/ui/progress/Progress.vue'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { toggleVariants } from '@/components/ui/toggle'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { toast } from '@/components/ui/toast'
import { DomainInfoModal } from '@/components/desktops'
import { getTemplateDetails } from '@/gen/oas/apiv4/'
import type { UserSharedTemplate } from '@/gen/oas/apiv4'

const router = useRouter()
const queryClient = useQueryClient()
const userStore = useUserStore()
const { t, d } = useI18n()

const { activeTab, isResolving: tabIsResolving } = useOwnershipTab({
  hasOwned: async () =>
    (await queryClient.fetchQuery(getUserTemplatesOptions())).templates.length > 0,
  hasShared: async () =>
    (await queryClient.fetchQuery(getUserSharedTemplatesOptions())).templates.length > 0
})

const TEMPLATES_SEARCH_INPUT_ID = 'templates-search'
const inputSearch = ref('')

const TEMPLATE_FILTER_CATEGORIES = ['visibility']

const templateFilterTags = ref(emptyFilterTags(TEMPLATE_FILTER_CATEGORIES))

const activeTemplateFilterCount = computed(() => countFilterTags(templateFilterTags.value))

const clearTemplateFilters = () => {
  templateFilterTags.value = emptyFilterTags(TEMPLATE_FILTER_CATEGORIES)
}

const templateFilterCategories = computed<FilterCategory[]>(() => {
  const templates = userTemplates.value?.templates ?? []
  const visible = templates.filter(isTemplateVisible).length
  return [
    {
      key: 'visibility',
      label: t('views.templates.filters.visibility.label'),
      options: [
        {
          value: 'visible',
          label: t('views.templates.filters.visibility.visible'),
          count: visible,
          icon: 'eye'
        },
        {
          value: 'hidden',
          label: t('views.templates.filters.visibility.hidden'),
          count: templates.length - visible,
          icon: 'eye-off'
        }
      ]
    }
  ]
})

// Queries
const {
  isPending: userTemplatesIsPending,
  isError: userTemplatesIsError,
  error: userTemplatesError,
  data: userTemplates
} = useQuery(getUserTemplatesOptions())

const {
  isFetching: sharedTemplatesIsFetching,
  isError: sharedTemplatesIsError,
  error: sharedTemplatesError,
  data: sharedTemplates
} = useQuery({
  ...getUserSharedTemplatesOptions(),
  enabled: computed(() => activeTab.value === 'shared')
})

// Table configuration
const tableHeaders = computed(() => {
  const baseHeaders = [
    { name: '', key: 'image', width: 'var(--spacing-48)' },
    {
      name: t('views.templates.table.headers.name'),
      key: 'name',
      sortable: true,
      width: 'minmax(var(--spacing-48), var(--spacing-80))'
    },
    {
      name: t('views.templates.table.headers.description'),
      key: 'description',
      sortable: true,
      width: 'minmax(var(--spacing-56), 1fr)'
    },
    {
      name: t('views.templates.table.headers.created'),
      key: 'accessed',
      sortable: true,
      width: 'max-content'
    }
  ]

  if (activeTab.value === 'shared') {
    baseHeaders.push({
      name: t('views.templates.table.headers.owner'),
      key: 'owner',
      sortable: true,
      width: 'minmax(var(--spacing-48), var(--spacing-64))'
    })
    baseHeaders.push(
      {
        name: t('views.templates.table.headers.category'),
        key: 'category_name',
        sortable: true,
        width: 'minmax(max-content, var(--spacing-40))'
      },
      {
        name: t('views.templates.table.headers.group'),
        key: 'group_name',
        sortable: true,
        width: 'minmax(max-content, var(--spacing-40))'
      }
    )
  }

  baseHeaders.push({ name: '', key: 'actions', width: 'max-content' })
  return baseHeaders
})

// The owner column sorts on the row value, so flatten the user object into a string.
const withOwnerName = (template: UserSharedTemplate) => ({
  ...template,
  owner: typeof template.user === 'string' ? template.user : (template.user?.name ?? '')
})

const visibleSharedTemplates = computed(() =>
  withoutTemplatesBeingCreated(sharedTemplates.value?.templates ?? [])
)

const tableRows = computed(() => {
  // Only owned templates carry a visibility flag, so the filter is theirs alone.
  if (activeTab.value === 'shared') {
    return visibleSharedTemplates.value.map(withOwnerName)
  }

  const visibility = templateFilterTags.value.visibility ?? []
  return (userTemplates.value?.templates || []).filter(
    (template) =>
      visibility.length === 0 ||
      visibility.includes(isTemplateVisible(template) ? 'visible' : 'hidden')
  )
})

// Unfiltered count of the active tab, to tell a first run from a fruitless search.
const totalTemplates = computed(() =>
  activeTab.value === 'shared'
    ? visibleSharedTemplates.value.length
    : (userTemplates.value?.templates?.length ?? 0)
)

const templatesArePending = computed(() =>
  tabIsResolving.value
    ? true
    : activeTab.value === 'shared'
      ? sharedTemplatesIsFetching.value || !sharedTemplates.value
      : userTemplatesIsPending.value
)

const isFirstRun = computed(() => !templatesArePending.value && totalTemplates.value === 0)

const emptyKind = computed(() => (activeTab.value === 'shared' ? 'shared-templates' : 'templates'))

// Modal state - unified structure
interface ModalData {
  id: string
  name: string
}

const deleteModalData = ref<ModalData | null>(null)
const convertModalData = ref<ModalData | null>(null)
const visibilityModalData = ref<(ModalData & { action: 'hide' | 'show' }) | null>(null)
const allowedModalData = ref<ModalData | null>(null)
const allowedError = ref('')

// Quota check
const quotaExceededModalData = ref<{
  title: string
  description: string
  cancelLabel: string
} | null>(null)
const templateCreationCheckIsPending = ref(false)
const desktopCreationCheckIsPending = ref(false)
const noDesktopsModalOpen = ref(false)

const handleWithTemplateQuotaCheck = async (callback: () => void) => {
  templateCreationCheckIsPending.value = true
  try {
    await queryClient.fetchQuery({
      ...checkQuotaNewTemplateOptions(),
      staleTime: QUOTA_STALE_TIME
    })
    templateCreationCheckIsPending.value = false
    callback()
  } catch {
    templateCreationCheckIsPending.value = false
    quotaExceededModalData.value = {
      title: t('components.templates.quota-exceeded-modal.title'),
      description: t('components.templates.quota-exceeded-modal.description'),
      cancelLabel: t('components.templates.quota-exceeded-modal.cancel')
    }
  }
}

const goToNewTemplate = () =>
  handleWithTemplateQuotaCheck(async () => {
    templateCreationCheckIsPending.value = true
    // A failed fetch is left to the form, which shows its own loading error.
    const hasTemplateSource = await queryClient
      .fetchQuery(getUserDesktopsOptions())
      .then(({ desktops }) => desktops.some((d) => resolveDesktopKind(d) === 'persistent'))
      .catch(() => true)
    templateCreationCheckIsPending.value = false
    if (!hasTemplateSource) {
      noDesktopsModalOpen.value = true
      return
    }
    router.push({ name: 'new-template' })
  })

const handleWithDesktopQuotaCheck = async (callback: () => void) => {
  desktopCreationCheckIsPending.value = true
  if (await canCreateAnyDesktop(queryClient, userStore.config?.show_temporal_tab !== false)) {
    desktopCreationCheckIsPending.value = false
    callback()
  } else {
    desktopCreationCheckIsPending.value = false
    quotaExceededModalData.value = {
      title: t('components.desktops.quota-exceeded-modal.title'),
      description: t('components.desktops.quota-exceeded-modal.description'),
      cancelLabel: t('components.templates.quota-exceeded-modal.cancel')
    }
  }
}

// Template Info Modal
const showTemplateInfoModal = ref(false)
const {
  mutate: fetchTemplateDetails,
  isPending: fetchTemplateDetailsIsPending,
  isError: fetchTemplateDetailsIsError,
  error: fetchTemplateDetailsError,
  data: templateDetails,
  variables: templateDetailsDesktopId,
  reset: resetTemplateDetails
} = useMutation({
  mutationFn: async (templateId: string) => {
    const { data } = await getTemplateDetails({
      path: {
        template_id: templateId
      },
      throwOnError: true
    })
    return data
  }
})

const openTemplateInfoModal = (templateId: string) => {
  fetchTemplateDetails(templateId)
  showTemplateInfoModal.value = true
}

const { mutate: updateTemplateAllowed, isPending: updateAllowedIsPending } = useMutation({
  ...updateTemplateAllowedMutation(),
  onSuccess: (_data, variables) => {
    queryClient.removeQueries({
      queryKey: getTemplateAllowedQueryKey({
        path: { template_id: variables.path.template_id }
      })
    })
    closeAllowedModal()
    toast.success(t('views.templates.alloweds.success'))
  },
  onError: () => {
    allowedError.value = t('views.templates.alloweds.error')
  }
})

const openAllowedModal = (data: ModalData) => {
  allowedError.value = ''
  allowedModalData.value = data
}

const closeAllowedModal = () => {
  allowedModalData.value = null
  allowedError.value = ''
}

const handleSaveAllowed = (selection: AllowedSelection) => {
  const templateId = allowedModalData.value?.id
  if (!templateId) return
  allowedError.value = ''
  updateTemplateAllowed({ path: { template_id: templateId }, body: selection })
}

const isNotReady = isTemplateNotReady
const rowStatus = (row: Record<string, unknown>) => templateStatus(row, activeTab.value === 'user')
const isCreating = (row: Record<string, unknown>) => rowStatus(row) === 'creating'
const rowCellClass = (row: Record<string, unknown>) => templateRowCellClass(rowStatus(row))

// `accessed` is only written on template create/duplicate, so it reads as the creation date
const TEMPLATE_DEFAULT_SORT = { key: 'accessed', desc: true }
</script>

<template>
  <!-- Quota Exceeded Modal -->
  <QuotaExceededModal
    :open="!!quotaExceededModalData"
    :title="quotaExceededModalData?.title ?? ''"
    :description="quotaExceededModalData?.description ?? ''"
    :cancel-label="quotaExceededModalData?.cancelLabel ?? ''"
    :cancel-to="{ name: 'templates' }"
    @close="quotaExceededModalData = null"
  />

  <AlertModal
    :open="noDesktopsModalOpen"
    level="warning"
    size="md"
    :title="t('components.empty.template-sources.title')"
    :description="t('components.empty.template-sources.description')"
    @close="noDesktopsModalOpen = false"
  >
    <template #footer>
      <Button hierarchy="link-gray" @click="noDesktopsModalOpen = false">
        {{ t('components.templates.no-desktops-modal.cancel') }}
      </Button>
      <Button
        icon="plus"
        @click="
          () => {
            noDesktopsModalOpen = false
            handleWithDesktopQuotaCheck(() => router.push({ name: 'new-desktop' }))
          }
        "
      >
        {{ t('components.templates.no-desktops-modal.new-desktop') }}
      </Button>
    </template>
  </AlertModal>

  <AllowedModal
    v-if="allowedModalData"
    open
    item-type="template"
    :item-id="allowedModalData.id"
    :item-name="allowedModalData.name"
    :loading="updateAllowedIsPending"
    :error="allowedError"
    @save="handleSaveAllowed"
    @close="closeAllowedModal"
  />

  <TemplateDeleteModal
    v-if="deleteModalData"
    :open="true"
    :template-id="deleteModalData.id"
    :template-name="deleteModalData.name"
    @close="deleteModalData = null"
  />

  <TemplateToDesktopModal
    v-if="convertModalData"
    :open="true"
    :template-id="convertModalData.id"
    :template-name="convertModalData.name"
    @close="convertModalData = null"
  />

  <TemplateToggleVisibilityModal
    v-if="visibilityModalData"
    :open="true"
    :action="visibilityModalData.action"
    :data="visibilityModalData"
    @close="visibilityModalData = null"
  />

  <DomainInfoModal
    :open="showTemplateInfoModal"
    :is-loading="fetchTemplateDetailsIsPending"
    :domain-id="templateDetailsDesktopId"
    :name="templateDetails?.name || ''"
    :description="templateDetails?.description"
    :vcpu="templateDetails?.vcpu"
    :ram="templateDetails?.memory"
    :boot-order="templateDetails?.boot_order.map((bo) => bo.name)"
    :disk-bus="templateDetails?.disk_bus?.name"
    :vga="templateDetails?.videos.map((vga) => vga.name)"
    :interfaces="templateDetails?.interfaces"
    :viewers="templateDetails?.viewers"
    :isos="templateDetails?.isos?.map((iso) => iso.name)"
    :reservables="templateDetails?.reservables?.vgpus"
    :credentials="templateDetails?.credentials"
    :kind="'template'"
    @close="
      () => {
        showTemplateInfoModal = false
        resetTemplateDetails()
      }
    "
  />

  <PageContainer>
    <div v-if="userTemplatesIsError || sharedTemplatesIsError" class="text-center text-error-500">
      <pre v-if="userTemplatesError">{{ userTemplatesError }}</pre>
      <pre v-if="sharedTemplatesError">{{ sharedTemplatesError }}</pre>
    </div>

    <PageToolbar>
      <template #tabs>
        <Tabs v-model="activeTab">
          <TabsList class="flex w-fit gap-[--spacing(1)] rounded-md">
            <TabsTrigger
              value="user"
              :class="toggleVariants({ variant: 'desktops-all', size: 'default' })"
            >
              <Icon name="user-03" stroke-color="currentColor" />
              {{ t('components.templates.template-type.owned') }}
            </TabsTrigger>
            <TabsTrigger
              value="shared"
              :class="toggleVariants({ variant: 'desktops-all', size: 'default' })"
            >
              <Icon name="share-06" stroke-color="currentColor" />
              {{ t('components.templates.template-type.shared') }}
            </TabsTrigger>
          </TabsList>
        </Tabs>
      </template>

      <template v-if="!isFirstRun" #search>
        <SearchInput
          :id="TEMPLATES_SEARCH_INPUT_ID"
          v-model="inputSearch"
          :placeholder="t('views.templates.filters.search.placeholder')"
        />
      </template>

      <template v-if="!isFirstRun && activeTab === 'user'" #filters>
        <FilterTags v-model="templateFilterTags" :categories="templateFilterCategories" />
      </template>

      <template v-if="!isFirstRun" #actions>
        <Button
          :icon="templateCreationCheckIsPending ? 'loading-02' : 'plus'"
          :icon-class="{
            'motion-safe:animate-[spin_2s_linear_infinite]': templateCreationCheckIsPending
          }"
          :disabled="templateCreationCheckIsPending"
          @click="goToNewTemplate"
          >{{ t('views.templates.new-template') }}</Button
        >
      </template>
    </PageToolbar>

    <TemplateDataTable
      v-model:search="inputSearch"
      :headers="tableHeaders"
      :rows="tableRows"
      :total-rows="totalTemplates"
      :loading="templatesArePending"
      :is-clickable="false"
      :row-cell-class="rowCellClass"
      :default-sort="TEMPLATE_DEFAULT_SORT"
      hide-toolbar
    >
      <template #empty="{ variant }">
        <EmptyState
          :kind="emptyKind"
          :variant="variant"
          :searching="inputSearch.length > 0"
          :active-filters="activeTab === 'user' ? activeTemplateFilterCount : 0"
          @clear-search="inputSearch = ''"
          @clear-filters="clearTemplateFilters()"
        >
          <template v-if="variant === 'first-run' && activeTab === 'user'" #actions>
            <Button
              :icon="templateCreationCheckIsPending ? 'loading-02' : 'plus'"
              :icon-class="{
                'motion-safe:animate-[spin_2s_linear_infinite]': templateCreationCheckIsPending
              }"
              :disabled="templateCreationCheckIsPending"
              size="lg"
              @click="goToNewTemplate"
              >{{ t('views.templates.new-template') }}</Button
            >
          </template>
        </EmptyState>
      </template>

      <template #cell-image="{ row }">
        <TemplateStatusImage :image-url="row.image.url" :status="rowStatus(row)">
          <ContextMenu>
            <ContextMenuTrigger class="absolute top-0 bottom-0 left-0 w-1/4 rounded-l-2xl">
            </ContextMenuTrigger>
            <ContextMenuContent class="bg-white border border-gray-warm-300 rounded-lg">
              <ContextMenuItem @click="copyToClipboard(row.id)">{{
                t('components.templates.datatable.debug-options.copy-id')
              }}</ContextMenuItem>
            </ContextMenuContent>
          </ContextMenu>
        </TemplateStatusImage>
      </template>

      <template #cell-name="{ row }">
        <div class="flex flex-col">
          <p class="text-sm font-semibold text-gray-warm-900 truncate">{{ row.name }}</p>
          <TemplateStatusBadge v-if="rowStatus(row)" :status="rowStatus(row)!" />
        </div>
      </template>

      <template #cell-description="{ row }">
        <div v-if="isCreating(row)">
          <div class="text-end text-xs mb-0.5">{{ templateProgressPercent(row.progress) }}%</div>
          <Progress
            class="h-2 text-info-400 w-50"
            :model-value="templateProgressPercent(row.progress)"
          />
        </div>
        <p v-else class="text-xs font-medium text-gray-warm-600 line-clamp-2">
          {{ row.description }}
        </p>
      </template>

      <template #cell-accessed="{ row }">
        <p class="text-sm text-gray-warm-900 whitespace-nowrap">
          {{ row.accessed ? d(row.accessed * 1000, { dateStyle: 'short' }) : '' }}
        </p>
      </template>

      <template #cell-owner="{ row }">
        <AvatarLabel :src="row.user.photo" :name="row.user.name" class="text-gray-warm-900" />
      </template>

      <template #cell-category_name="{ row }">
        <p class="text-sm text-gray-warm-900 truncate">{{ row.category_name }}</p>
      </template>

      <template #cell-group_name="{ row }">
        <p class="text-sm text-gray-warm-900 truncate">{{ row.group_name }}</p>
      </template>

      <template v-if="activeTab === 'user'" #cell-actions="{ row }">
        <div class="flex gap-4">
          <Tooltip>
            <TooltipTrigger as-child>
              <Button
                hierarchy="secondary-gray"
                icon="info-circle"
                class="aspect-square p-[10px]"
                :aria-label="t('views.templates.table.actions.info')"
                :disabled="isCreating(row)"
                @click="openTemplateInfoModal(row.id)"
              />
            </TooltipTrigger>
            <TooltipContent :title="t('views.templates.table.actions.info')" />
          </Tooltip>

          <Tooltip>
            <TooltipTrigger as-child>
              <Button
                hierarchy="secondary-gray"
                :icon="isTemplateVisible(row) ? 'eye' : 'eye-off'"
                class="aspect-square p-[10px]"
                :disabled="isCreating(row)"
                :aria-label="
                  t(`views.templates.table.actions.${isTemplateVisible(row) ? 'hide' : 'show'}`)
                "
                @click="
                  visibilityModalData = {
                    id: row.id,
                    name: row.name,
                    action: isTemplateVisible(row) ? 'hide' : 'show'
                  }
                "
              />
            </TooltipTrigger>
            <TooltipContent
              :title="
                t(`views.templates.table.actions.${isTemplateVisible(row) ? 'hide' : 'show'}`)
              "
            />
          </Tooltip>

          <Tooltip>
            <TooltipTrigger as-child>
              <span class="inline-flex">
                <DropdownMenu>
                  <DropdownMenuTrigger as-child>
                    <Button
                      hierarchy="secondary-gray"
                      icon="dots-vertical"
                      class="aspect-square p-[10px]"
                      :aria-label="t('common.actions.more')"
                      :disabled="isCreating(row)"
                    />
                  </DropdownMenuTrigger>

                  <DropdownMenuContent
                    class="bg-white border border-gray-warm-300 rounded-lg"
                    align="end"
                  >
                    <DropdownMenuGroup>
                      <DropdownMenuItem
                        @click="
                          router.push({ name: 'edit-template', params: { templateId: row.id } })
                        "
                      >
                        <Button
                          size="sm"
                          class="mr-2 w-full justify-start"
                          hierarchy="link-gray"
                          icon="edit-01"
                          icon-size="md"
                        >
                          {{ t('views.templates.table.actions.edit') }}
                        </Button>
                      </DropdownMenuItem>
                      <DropdownMenuItem @click="openAllowedModal({ id: row.id, name: row.name })">
                        <Button
                          size="sm"
                          class="mr-2 w-full justify-start"
                          hierarchy="link-gray"
                          icon="users-01"
                          icon-size="md"
                        >
                          {{ t('views.templates.table.actions.update-alloweds') }}
                        </Button>
                      </DropdownMenuItem>
                      <DropdownMenuItem
                        :disabled="isNotReady(row)"
                        @click="
                          handleWithDesktopQuotaCheck(
                            () => (convertModalData = { id: row.id, name: row.name })
                          )
                        "
                      >
                        <Button
                          size="sm"
                          class="mr-2 w-full justify-start"
                          hierarchy="link-gray"
                          icon="monitor-02"
                          icon-size="md"
                        >
                          {{ t('views.templates.table.actions.template-to-desktop') }}
                        </Button>
                      </DropdownMenuItem>
                      <DropdownMenuItem
                        :disabled="templateCreationCheckIsPending || isNotReady(row)"
                        @click="
                          handleWithTemplateQuotaCheck(() =>
                            router.push({
                              name: 'duplicate-template',
                              params: { templateId: row.id }
                            })
                          )
                        "
                      >
                        <Button
                          size="sm"
                          class="mr-2 w-full justify-start"
                          hierarchy="link-gray"
                          icon="copy-07"
                          icon-size="md"
                        >
                          {{ t('views.templates.table.actions.duplicate') }}
                        </Button>
                      </DropdownMenuItem>
                      <DropdownMenuItem
                        class="hover:bg-error-50 focus:bg-error-50"
                        @click="deleteModalData = { id: row.id, name: row.name }"
                      >
                        <Button
                          size="sm"
                          class="mr-2 w-full justify-start text-error-700"
                          hierarchy="link-gray"
                          icon="trash-04"
                          icon-size="md"
                        >
                          {{ t('views.templates.table.actions.delete') }}
                        </Button>
                      </DropdownMenuItem>
                    </DropdownMenuGroup>
                  </DropdownMenuContent>
                </DropdownMenu>
              </span>
            </TooltipTrigger>
            <TooltipContent :title="t('common.actions.more')" />
          </Tooltip>
        </div>
      </template>

      <template v-else #cell-actions="{ row }">
        <div class="flex gap-4">
          <Tooltip>
            <TooltipTrigger as-child>
              <Button
                hierarchy="secondary-gray"
                icon="info-circle"
                class="aspect-square p-[10px]"
                :aria-label="t('views.templates.table.actions.info')"
                :disabled="isCreating(row)"
                @click="openTemplateInfoModal(row.id)"
              />
            </TooltipTrigger>
            <TooltipContent :title="t('views.templates.table.actions.info')" />
          </Tooltip>

          <Tooltip>
            <TooltipTrigger as-child>
              <Button
                hierarchy="secondary-gray"
                icon="copy-07"
                class="aspect-square p-[10px]"
                :aria-label="t('views.templates.table.actions.duplicate')"
                :disabled="templateCreationCheckIsPending || isNotReady(row)"
                @click="
                  handleWithTemplateQuotaCheck(() =>
                    router.push({ name: 'duplicate-template', params: { templateId: row.id } })
                  )
                "
              />
            </TooltipTrigger>
            <TooltipContent :title="t('views.templates.table.actions.duplicate')" />
          </Tooltip>
        </div>
      </template>
    </TemplateDataTable>
  </PageContainer>
</template>

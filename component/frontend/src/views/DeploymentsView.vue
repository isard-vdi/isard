<script setup lang="ts">
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'
import DataTable from '@/components/data-table/DataTable.vue'
import { useI18n } from 'vue-i18n'
import { computed, ref } from 'vue'
import {
  getAllDeploymentsOptions,
  checkQuotaNewDeploymentOptions,
  editDeploymentUsersMutation,
  getDeploymentAllowedQueryKey,
  getDeploymentCoOwnersOptions,
  getDeploymentCoOwnersQueryKey,
  updateDeploymentCoOwnersMutation
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'
import { type ErrorResponse, type OwnedDeployment } from '@/gen/oas/apiv4'
import {
  visibilityKey,
  visibilityStateFromCounts,
  visibilityStyle,
  VISIBILITY_LABELS,
  type VisibilityKey
} from '@/lib/deployment-visibility'
import { QuotaExceededModal } from '@/components/modal'
import { AllowedModal, type AllowedOption, type AllowedSelection } from '@/components/modal/allowed'
import { toast } from '@/components/ui/toast'
import { DeleteModal } from '@/components/deployments/actions/delete-modal'
import Skeleton from '@/components/ui/skeleton/Skeleton.vue'
import Badge from '@/components/badge/Badge.vue'
import DomainImage from '@/components/domain/DomainImage.vue'
import { Icon } from '@/components/icon'
import { TruncatedText } from '@/components/truncated-text'
import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem
} from '@/components/ui/dropdown-menu'
import { Button } from '@/components/ui/button'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { RouterLink, useRoute, useRouter, type RouteLocationRaw } from 'vue-router'
import { cn, copyToClipboard } from '@/lib/utils'
import {
  ContextMenu,
  ContextMenuTrigger,
  ContextMenuContent,
  ContextMenuItem
} from '@/components/ui/context-menu'
import { QUOTA_STALE_TIME } from '@/lib/constants'
import { RecreateModal } from '@/components/deployments/actions/recreate-modal'
import { DownloadCsvModal } from '@/components/deployments/actions/download-csv-modal'
import { DeploymentStartedDesktopsModal } from '@/components/deployments/actions/started-desktops-modal'
import { useDeploymentEditGuard } from '@/composables/useDeploymentEditGuard'
import { EmptyState, PageContainer, PageToolbar, SearchInput } from '@/components/page'
import {
  FilterTags,
  countFilterTags,
  emptyFilterTags,
  type FilterCategory
} from '@/components/filter-tags'

const { t } = useI18n()
const router = useRouter()

const { guarded, editRoute, onEditClick, closeGuard } = useDeploymentEditGuard()
const route = useRoute()
const queryClient = useQueryClient()

// Queries
const {
  isPending: deploymentsArePending,
  isError: deploymentsIsError,
  error: deploymentsError,
  data: deployments
} = useQuery(getAllDeploymentsOptions())

// New deployments quota check
const showQuotaExceededModal = ref(false)
const checkQuotaIsPending = ref(false)

const goToNewDeployment = async () => {
  checkQuotaIsPending.value = true
  try {
    await queryClient.fetchQuery({
      ...checkQuotaNewDeploymentOptions(),
      staleTime: QUOTA_STALE_TIME
    })
    checkQuotaIsPending.value = false
    router.push({ name: 'new-deployment' })
  } catch {
    checkQuotaIsPending.value = false
    showQuotaExceededModal.value = true
  }
}

// Filters
const DEPLOYMENT_FILTER_CATEGORIES = ['status']

const deploymentFilterTags = ref(emptyFilterTags(DEPLOYMENT_FILTER_CATEGORIES))

const activeDeploymentFilterCount = computed(() => countFilterTags(deploymentFilterTags.value))

const clearDeploymentFilters = () => {
  deploymentFilterTags.value = emptyFilterTags(DEPLOYMENT_FILTER_CATEGORIES)
}

// Derived from the counts, not from tag_visible alone: that flag is the OR
// over the desktops, so it cannot tell "all visible" from "some visible".
const deploymentVisibility = (deployment: OwnedDeployment): VisibilityKey =>
  visibilityKey(
    visibilityStateFromCounts(
      deployment.visible_desktops,
      deployment.total_desktops,
      !!deployment.tag_visible
    )
  )

const VISIBILITY_FILTER_ORDER: VisibilityKey[] = ['visible', 'partial', 'hidden']

const deploymentFilterCategories = computed<FilterCategory[]>(() => {
  const all = deployments.value?.deployments ?? []
  return [
    {
      key: 'status',
      label: t('views.deployments.filters.status.label'),
      options: VISIBILITY_FILTER_ORDER.map((key) => ({
        value: key,
        label: t(`views.deployments.filters.status.${key}`),
        count: all.filter((deployment) => deploymentVisibility(deployment) === key).length,
        icon: visibilityStyle(key).icon,
        tone: visibilityStyle(key).filterTone
      }))
    }
  ]
})

// The API returns deployments unordered (owned, then co-owned), and they
// carry no date to sort by recency like the other tables do.
const DEPLOYMENTS_DEFAULT_SORT = { key: 'name', desc: false }

const filteredDeployments = computed(() => {
  const allDeployments = deployments.value?.deployments ?? []
  return allDeployments.filter(areDeploymentsVisible).map((deployment) => ({
    ...deployment,
    // Only feeds the column's sort, so "5/15" lands between "0/24" and
    // "12/12" rather than by raw visible count.
    visibility_ratio: deployment.total_desktops
      ? deployment.visible_desktops / deployment.total_desktops
      : Number(!!deployment.tag_visible)
  }))
})

// Visibility
const areDeploymentsVisible = (deployments: OwnedDeployment) => {
  //  Search filter
  const matchesSearch =
    inputSearch.value.toLowerCase() === '' ||
    deployments.name.toLowerCase().includes(inputSearch.value.toLowerCase()) ||
    deployments.description?.toLowerCase().includes(inputSearch.value.toLowerCase())

  const statuses = deploymentFilterTags.value.status ?? []
  const matchesVisibility =
    statuses.length === 0 || statuses.includes(deploymentVisibility(deployments))

  return matchesSearch && matchesVisibility
}

const inputSearch = ref<string>('')

// Data Table Header
const header = computed(() => [
  {
    key: 'image',
    name: '',
    sortable: false,
    width: 'min-content',
    cellClass: 'pl-3.5'
  },
  {
    key: 'name',
    name: t('views.deployments.data-table.headers.name'),
    sortable: true
  },
  {
    key: 'description',
    name: t('views.deployments.data-table.headers.description'),
    sortable: true
  },
  {
    key: 'visibility_ratio',
    name: t('views.deployments.data-table.headers.visibility'),
    sortable: true,
    width: 'minmax(max-content, 120px)'
  },
  {
    key: 'started_desktops',
    name: t('views.deployments.data-table.headers.started-desktops'),
    sortable: true,
    width: 'minmax(max-content, 120px)',
    headerClass: 'justify-center'
  },
  {
    key: 'total_users',
    name: t('views.deployments.data-table.headers.total-users'),
    sortable: true,
    width: 'minmax(max-content, 120px)',
    headerClass: 'justify-center'
  },
  {
    key: 'dropdown_menu',
    name: '',
    sortable: false,
    width: 'max-content'
  }
])

// Unfiltered count, to tell a first run from a fruitless search.
const totalDeployments = computed(() => deployments.value?.deployments?.length ?? 0)

const isFirstRun = computed(() => !deploymentsArePending.value && totalDeployments.value === 0)

const isHidden = (deployment: OwnedDeployment) => deploymentVisibility(deployment) === 'hidden'

const ROW_MARK =
  "relative before:absolute before:inset-y-3 before:left-0 before:w-[3px] before:rounded-full before:content-['']"
const deploymentRowClass = (row: Record<string, unknown>) =>
  isHidden(row as OwnedDeployment)
    ? `${ROW_MARK} bg-gray-warm-100 before:bg-gray-warm-300`
    : `${ROW_MARK} before:bg-secondary-2-500`

const countBadgeClass = (row: Record<string, unknown>) =>
  isHidden(row as OwnedDeployment) && 'bg-base-white'

const visibilityLabel = (deployment: OwnedDeployment) =>
  t('views.deployments.visibility.tooltip', {
    state: t(VISIBILITY_LABELS[deploymentVisibility(deployment)]),
    visible: deployment.visible_desktops,
    total: deployment.total_desktops
  })

const visibilityFraction = (deployment: OwnedDeployment) =>
  `${deployment.visible_desktops}/${deployment.total_desktops}`

const startedFraction = (deployment: OwnedDeployment) =>
  `${deployment.started_desktops}/${deployment.total_desktops}`

const longest = (texts: string[]) =>
  texts.reduce((widest, text) => (text.length > widest.length ? text : widest), '')
const widestBadgeText = computed(() => {
  const all = deployments.value?.deployments ?? []
  return {
    visibility: longest(all.map(visibilityFraction)),
    started: longest(all.map(startedFraction)),
    users: longest(all.map((deployment) => String(deployment.total_users)))
  }
})

const badgeState = (deployment: OwnedDeployment) => {
  const style = visibilityStyle(deploymentVisibility(deployment))
  return {
    color: style.color,
    icon: style.icon,
    iconColor: style.iconColor,
    content: visibilityFraction(deployment),
    widthOf: widestBadgeText.value.visibility,
    shape: 'square' as const,
    size: 'sm' as const,
    class: cn('gap-1.5 whitespace-nowrap tabular-nums', style.badgeClass)
  }
}

interface DeploymentAction {
  key: string
  icon: string
  label: string
  destructive?: boolean
  disabledFor?: (deployment: OwnedDeployment) => boolean
  disabledTooltip?: string
  hiddenFor?: (deployment: OwnedDeployment) => boolean
  to?: (deployment: OwnedDeployment) => RouteLocationRaw
  fn?: (deployment: OwnedDeployment, event: MouseEvent) => void
}

const dropdownActions = computed<DeploymentAction[]>(() => [
  {
    key: 'edit',
    icon: 'edit-01',
    label: t('views.deployments.dropdown.buttons.edit'),
    to: (deployment: OwnedDeployment) => editRoute(deployment.id),
    fn: (deployment: OwnedDeployment, event: MouseEvent) => onEditClick(event, deployment.id)
  },
  {
    key: 'alloweds',
    icon: 'users-01',
    label: t('views.deployments.dropdown.buttons.alloweds'),
    fn: (deployment: OwnedDeployment) => {
      allowedError.value = ''
      allowedModalDeploymentData.value = { id: deployment.id, name: deployment.name }
    }
  },
  {
    key: 'co-owners',
    icon: 'users-plus',
    label: t('views.deployments.dropdown.buttons.co-owners'),
    fn: (deployment: OwnedDeployment) => {
      coOwnersError.value = ''
      coOwnersModalDeploymentData.value = {
        id: deployment.id,
        name: deployment.name,
        coOwner: deployment.co_owner
      }
    }
  },
  {
    key: 'download',
    icon: 'download-02',
    label: t('views.deployments.dropdown.buttons.download-viewer'),
    fn: (deployment: OwnedDeployment) => {
      downloadCsvModalDeploymentData.value = { id: deployment.id, name: deployment.name }
      showDownloadCsvModal.value = true
    }
  },
  {
    key: 'recreate',
    icon: 'refresh-cw-04',
    label: t('views.deployments.dropdown.buttons.recreate'),
    fn: (deployment: OwnedDeployment) => {
      recreateModalDeploymentData.value = { id: deployment.id, name: deployment.name }
      showRecreateModal.value = true
    }
  },
  {
    key: 'manage-visibility',
    icon: 'eye',
    label: t('views.deployments.dropdown.buttons.manage-visibility'),
    fn: (deployment: OwnedDeployment) =>
      router.push({ name: 'deployment-visibility', params: { deploymentId: deployment.id } })
  },
  {
    key: 'reserve',
    icon: 'calendar',
    label: t('views.deployments.dropdown.buttons.reserve'),
    hiddenFor: (deployment: OwnedDeployment) => !deployment.needs_booking,
    to: (deployment: OwnedDeployment) => ({
      name: 'booking',
      params: { type: 'deployment', id: deployment.id }
    })
  },
  {
    key: 'delete',
    icon: 'trash-04',
    label: t('views.deployments.dropdown.buttons.delete'),
    destructive: true,
    hiddenFor: (deployment: OwnedDeployment) => deployment.co_owner,
    fn: (deployment: OwnedDeployment) =>
      (deleteModalDeploymentData.value = { id: deployment.id, name: deployment.name })
  }
])

const showDeleteModal = computed(() => deleteModalDeploymentData.value !== null)
const deleteModalDeploymentData = ref<{
  id: string
  name: string
} | null>(null)

const closeDeleteModal = () => {
  deleteModalDeploymentData.value = null
}

const showRecreateModal = ref(false)
const recreateModalDeploymentData = ref<{
  id: string
  name: string
} | null>(null)

const closeRecreateModal = () => (showRecreateModal.value = false)

const showDownloadCsvModal = ref(false)
const downloadCsvModalDeploymentData = ref<{
  id: string
  name: string
} | null>(null)

const visibleDropdownActions = (deployment: OwnedDeployment) =>
  dropdownActions.value.filter((action) => !action.hiddenFor?.(deployment))

const coOwnersModalDeploymentData = ref<{ id: string; name: string; coOwner: boolean } | null>(null)
const coOwnersDeploymentId = computed(() => coOwnersModalDeploymentData.value?.id ?? '')
const coOwnersError = ref('')

const { data: coOwners } = useQuery({
  ...getDeploymentCoOwnersOptions({ path: { deployment_id: coOwnersDeploymentId.value } }),
  queryKey: computed(() =>
    getDeploymentCoOwnersQueryKey({ path: { deployment_id: coOwnersDeploymentId.value } })
  ),
  enabled: computed(() => !!coOwnersDeploymentId.value)
})

const coOwnersSelection = computed<AllowedSelection | undefined>(() =>
  coOwners.value
    ? { groups: false, users: coOwners.value.co_owners.map((user) => user.id) }
    : undefined
)

const coOwnersOwnerName = computed(() => coOwners.value?.owner.name ?? '')

const preselectedCoOwners = computed<AllowedOption[] | undefined>(() =>
  coOwners.value?.co_owners.map((user) => ({
    value: user.id,
    label: user.name,
    subLabel: user.uid ?? undefined,
    avatar: user.photo ?? ''
  }))
)

const { mutate: updateCoOwners, isPending: updateCoOwnersIsPending } = useMutation({
  ...updateDeploymentCoOwnersMutation(),
  onSuccess: (_data, variables) => {
    queryClient.removeQueries({
      queryKey: getDeploymentCoOwnersQueryKey({
        path: { deployment_id: variables.path.deployment_id }
      })
    })
    closeCoOwnersModal()
    toast.success(t('components.deployments.co-owners-modal.success'))
  },
  onError: () => {
    coOwnersError.value = t('components.deployments.co-owners-modal.error')
  }
})

const closeCoOwnersModal = () => {
  coOwnersModalDeploymentData.value = null
  coOwnersError.value = ''
}

const handleSaveCoOwners = (selection: AllowedSelection) => {
  const deploymentId = coOwnersDeploymentId.value
  if (!deploymentId) return
  coOwnersError.value = ''
  updateCoOwners({
    path: { deployment_id: deploymentId },
    body: { co_owners: Array.isArray(selection.users) ? selection.users : [] }
  })
}

const allowedModalDeploymentData = ref<{ id: string; name: string } | null>(null)
const allowedError = ref('')

const { mutate: editDeploymentUsers, isPending: updateAllowedIsPending } = useMutation({
  ...editDeploymentUsersMutation(),
  onSuccess: (_data, variables) => {
    queryClient.removeQueries({
      queryKey: getDeploymentAllowedQueryKey({
        path: { deployment_id: variables.path.deployment_id }
      })
    })
    closeAllowedModal()
    toast.success(t('views.deployments.alloweds.success'))
  },
  onError: (error) => {
    allowedError.value =
      (error as ErrorResponse)?.description_code === 'cant_edit_booked_deployment'
        ? t('views.deployments.alloweds.blocked')
        : t('views.deployments.alloweds.error')
  }
})

const closeAllowedModal = () => {
  allowedModalDeploymentData.value = null
  allowedError.value = ''
}

const handleSaveAllowed = (selection: AllowedSelection) => {
  const deploymentId = allowedModalDeploymentData.value?.id
  if (!deploymentId) return
  allowedError.value = ''
  editDeploymentUsers({ path: { deployment_id: deploymentId }, body: { allowed: selection } })
}

const goToDeployment = (row: any) => {
  if (!row?.id) return
  router.push({ name: 'deployment', params: { deploymentId: row.id } })
}

const DEPLOYMENTS_SEARCH_INPUT_ID = 'deployments-search'
</script>

<template>
  <QuotaExceededModal
    :open="showQuotaExceededModal"
    :title="t('components.deployments.quota-exceeded-modal.title')"
    :description="t('components.deployments.quota-exceeded-modal.description')"
    :cancel-label="t('components.deployments.quota-exceeded-modal.cancel')"
    :cancel-to="{ name: 'deployments' }"
    @close="showQuotaExceededModal = false"
  />
  <AllowedModal
    v-if="allowedModalDeploymentData"
    open
    item-type="deployment"
    :item-id="allowedModalDeploymentData.id"
    :item-name="allowedModalDeploymentData.name"
    :warning="t('views.deployments.alloweds.warning')"
    require-selection
    :supports-everyone="false"
    :loading="updateAllowedIsPending"
    :error="allowedError"
    @save="handleSaveAllowed"
    @close="closeAllowedModal"
  />
  <AllowedModal
    v-if="coOwnersModalDeploymentData"
    open
    users-only
    :roles="['advanced', 'manager', 'admin']"
    :supports-everyone="false"
    :selection="coOwnersSelection"
    :preselected-users="preselectedCoOwners"
    item-type="deployment"
    :item-name="coOwnersModalDeploymentData.name"
    :title="t('components.deployments.co-owners-modal.title')"
    :description="
      t('components.deployments.co-owners-modal.description', { owner: coOwnersOwnerName })
    "
    :readonly="coOwnersModalDeploymentData.coOwner"
    :warning="
      t(
        coOwnersModalDeploymentData.coOwner
          ? 'components.deployments.co-owners-modal.co-owner-warning'
          : 'components.deployments.co-owners-modal.warning'
      )
    "
    :loading="updateCoOwnersIsPending"
    :error="coOwnersError"
    @save="handleSaveCoOwners"
    @close="closeCoOwnersModal"
  />
  <RecreateModal
    :open="showRecreateModal"
    :deployment-id="recreateModalDeploymentData?.id || ''"
    :deployment-name="recreateModalDeploymentData?.name"
    :onSuccess="closeRecreateModal"
    @close="closeRecreateModal"
  />
  <DownloadCsvModal
    v-model:open="showDownloadCsvModal"
    :deployment-id="downloadCsvModalDeploymentData?.id || ''"
    :deployment-name="downloadCsvModalDeploymentData?.name || ''"
  />
  <DeleteModal
    :open="showDeleteModal"
    :deployment-id="deleteModalDeploymentData?.id || ''"
    :deployment-name="deleteModalDeploymentData?.name"
    :on-success="closeDeleteModal"
    @close="closeDeleteModal"
  />
  <DeploymentStartedDesktopsModal
    v-if="guarded"
    open
    :deployment-id="guarded.deploymentId"
    :started-count="guarded.startedCount"
    show-manage-link
    @close="closeGuard"
  />
  <PageContainer>
    <div v-if="deploymentsIsError" class="text-center text-error-500">
      <pre>{{ deploymentsError }}</pre>
    </div>
    <PageToolbar v-if="!isFirstRun">
      <template #search>
        <SearchInput
          :id="DEPLOYMENTS_SEARCH_INPUT_ID"
          v-model="inputSearch"
          :placeholder="t('views.deployments.filters.search.placeholder')"
        />
      </template>
      <template #filters>
        <FilterTags v-model="deploymentFilterTags" :categories="deploymentFilterCategories" />
      </template>
      <template #actions>
        <Button
          :disabled="checkQuotaIsPending"
          :icon="checkQuotaIsPending ? 'loading-02' : 'plus'"
          :icon-class="cn(checkQuotaIsPending && 'motion-safe:animate-[spin_2s_linear_infinite]')"
          @click="goToNewDeployment"
        >
          {{ t('router.deployments.new.title') }}
        </Button>
      </template>
    </PageToolbar>
    <div v-if="deploymentsArePending" class="flex flex-col gap-4 mt-8">
      <div v-for="n in 4" :key="'skeleton-row-' + n">
        <Skeleton class="h-16 w-full rounded-r-2xl" />
      </div>
    </div>
    <template v-else-if="filteredDeployments.length > 0">
      <DataTable
        :headers="header"
        :rows="filteredDeployments"
        :is-clickable="true"
        :default-sort="DEPLOYMENTS_DEFAULT_SORT"
        row-class="hover:bg-brand-100"
        :get-row-class="deploymentRowClass"
        cell-class="h-19"
        sticky-header
        sticky-footer
        @row-click="goToDeployment"
      >
        <template #cell-image="{ row }">
          <DomainImage
            :image-url="row.image?.url"
            variant="compact"
            :class="
              cn('size-12 shrink-0 rounded-lg', isHidden(row as OwnedDeployment) && 'opacity-60')
            "
          >
            <ContextMenu>
              <ContextMenuTrigger class="absolute inset-0" />
              <ContextMenuContent class="bg-white border border-gray-warm-300 rounded-lg">
                <ContextMenuItem @click.stop="copyToClipboard(row.id)">{{
                  t('views.deployments.data-table.debug-options.copy-id')
                }}</ContextMenuItem>
              </ContextMenuContent>
            </ContextMenu>
          </DomainImage>
        </template>
        <template #cell-visibility_ratio="{ row }">
          <Tooltip>
            <TooltipTrigger as-child>
              <Badge
                v-bind="badgeState(row as OwnedDeployment)"
                :aria-label="visibilityLabel(row as OwnedDeployment)"
              />
            </TooltipTrigger>
            <TooltipContent :title="visibilityLabel(row as OwnedDeployment)" />
          </Tooltip>
        </template>
        <template #cell-name="{ row }">
          <div class="flex min-w-0 flex-col gap-0.5">
            <div class="text-sm font-semibold text-brand-700">{{ row.name }}</div>
            <div
              v-if="isHidden(row as OwnedDeployment)"
              class="inline-flex w-max max-w-full items-center gap-1.5 text-xs font-semibold text-gray-warm-600"
            >
              <Icon
                name="eye-off"
                class="size-3.5 shrink-0"
                stroke-color="currentColor"
                aria-hidden="true"
              />
              <span class="truncate">{{ t('views.deployments.visibility.hidden') }}</span>
            </div>
          </div>
        </template>
        <template #cell-description="{ row }">
          <TruncatedText
            v-if="row.description"
            :title="row.description"
            :lines="2"
            class="text-xs text-gray-warm-600"
          />
        </template>
        <template #cell-started_desktops="{ row }">
          <div class="flex w-full justify-center">
            <div class="grid">
              <span
                aria-hidden="true"
                class="invisible col-start-1 row-start-1 h-0 overflow-hidden whitespace-nowrap pr-6 text-xs font-semibold"
              >
                {{ t('views.deployments.data-table.headers.started-desktops') }}
              </span>
              <Badge
                color="gray"
                shape="square"
                size="sm"
                :content="startedFraction(row as OwnedDeployment)"
                :width-of="widestBadgeText.started"
                :class="
                  cn(
                    'col-start-1 row-start-1 gap-1.5 justify-self-start whitespace-nowrap tabular-nums',
                    !row.started_desktops && 'text-gray-warm-500',
                    countBadgeClass(row)
                  )
                "
              >
                <template #leading>
                  <span
                    aria-hidden="true"
                    class="flex size-3.5 shrink-0 items-center justify-center"
                  >
                    <span
                      :class="
                        cn(
                          'size-2 rounded-full',
                          row.started_desktops
                            ? 'bg-success-500 ring-3 ring-success-100'
                            : 'ring-[1.5px] ring-inset ring-gray-warm-300'
                        )
                      "
                    />
                  </span>
                </template>
              </Badge>
            </div>
          </div>
        </template>
        <template #cell-total_users="{ row }">
          <div class="flex w-full justify-center">
            <div class="grid">
              <span
                aria-hidden="true"
                class="invisible col-start-1 row-start-1 h-0 overflow-hidden whitespace-nowrap pr-6 text-xs font-semibold"
              >
                {{ t('views.deployments.data-table.headers.total-users') }}
              </span>
              <Badge
                color="gray"
                shape="square"
                size="sm"
                icon="user-03"
                :content="String(row.total_users)"
                :width-of="widestBadgeText.users"
                :class="
                  cn(
                    'col-start-1 row-start-1 gap-1.5 justify-self-start whitespace-nowrap tabular-nums',
                    countBadgeClass(row)
                  )
                "
              />
            </div>
          </div>
        </template>
        <template #cell-dropdown_menu="{ row }">
          <Tooltip>
            <TooltipTrigger as-child>
              <span class="inline-flex" @click.stop @keydown.enter.stop @keydown.space.stop>
                <DropdownMenu>
                  <DropdownMenuTrigger>
                    <Button
                      hierarchy="secondary-gray"
                      icon="dots-vertical"
                      class="aspect-square p-[10px]"
                    />
                  </DropdownMenuTrigger>
                  <DropdownMenuContent
                    class="bg-white border border-gray-warm-300 rounded-lg"
                    align="end"
                  >
                    <DropdownMenuGroup>
                      <DropdownMenuItem
                        v-for="action in visibleDropdownActions(row)"
                        :key="action.key"
                        :class="{ 'hover:bg-error-50 focus:bg-error-50': action.destructive }"
                        :as="action.to ? RouterLink : undefined"
                        :to="action.to?.(row)"
                        @click.capture="action.fn?.(row, $event)"
                      >
                        <Button
                          size="sm"
                          class="mr-2 w-full justify-start"
                          :class="{ 'text-error-700': action.destructive }"
                          hierarchy="link-gray"
                          :icon="action.icon"
                          icon-size="md"
                        >
                          {{ action.label }}
                        </Button>
                      </DropdownMenuItem>
                    </DropdownMenuGroup>
                  </DropdownMenuContent>
                </DropdownMenu>
              </span>
            </TooltipTrigger>
            <TooltipContent :title="t('common.actions.more')" />
          </Tooltip>
        </template>
      </DataTable>
    </template>
    <EmptyState
      v-else
      kind="deployments"
      :variant="isFirstRun ? 'first-run' : 'no-results'"
      :searching="inputSearch.length > 0"
      :active-filters="activeDeploymentFilterCount"
      @clear-search="inputSearch = ''"
      @clear-filters="clearDeploymentFilters"
    >
      <template v-if="isFirstRun" #actions>
        <Button
          :disabled="checkQuotaIsPending"
          :icon="checkQuotaIsPending ? 'loading-02' : 'plus'"
          :icon-class="cn(checkQuotaIsPending && 'motion-safe:animate-[spin_2s_linear_infinite]')"
          size="lg"
          @click="goToNewDeployment"
        >
          {{ t('router.deployments.new.title') }}
        </Button>
      </template>
    </EmptyState>
  </PageContainer>
</template>

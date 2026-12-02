import { TemplateStatusEnum } from '@/gen/oas/apiv4'

export type TemplateStatus = 'creating' | 'failed' | 'hidden'

// Legacy rows come back without the field and are visible.
export const isTemplateVisible = (template: { enabled?: boolean }) => template.enabled !== false

export const isTemplateFailed = (template: Record<string, unknown>) =>
  template.status === TemplateStatusEnum.FAILED

// Mirrors DesktopsProcessed.UNUSABLE_TEMPLATE_STATUSES in the backend.
export const UNUSABLE_TEMPLATE_STATUSES: ReadonlySet<string> = new Set<string>([
  TemplateStatusEnum.CREATING_TEMPLATE,
  TemplateStatusEnum.FAILED,
  TemplateStatusEnum.MAINTENANCE,
  TemplateStatusEnum.DOWNLOAD_STARTING,
  TemplateStatusEnum.DOWNLOADING
])

export const isTemplateBeingCreated = (template: Record<string, unknown>) =>
  template.status === TemplateStatusEnum.CREATING_TEMPLATE

// Progress only reaches the owner, so the shared list leaves these rows out.
export const withoutTemplatesBeingCreated = <T extends Record<string, unknown>>(templates: T[]) =>
  templates.filter((template) => !isTemplateBeingCreated(template))

export const isTemplateNotReady = (template: Record<string, unknown>) =>
  UNUSABLE_TEMPLATE_STATUSES.has(template.status as string)

// Only owned templates carry a visibility flag, so `owned` gates the hidden status.
export const templateStatus = (
  template: Record<string, unknown>,
  owned: boolean
): TemplateStatus | undefined => {
  if (template.status === TemplateStatusEnum.CREATING_TEMPLATE) return 'creating'
  if (isTemplateFailed(template)) return 'failed'
  if (owned && !isTemplateVisible(template as { enabled?: boolean })) return 'hidden'
  return undefined
}

const ROW_CELL_CLASS: Record<TemplateStatus, string> = {
  creating: 'bg-info-25 border-info-300',
  failed: 'bg-error-25 border-error-300',
  hidden: 'bg-gray-warm-100 border-gray-warm-400 border-dashed'
}

export const templateProgressPercent = (progress: unknown): number =>
  (progress as { total_percent?: number } | undefined)?.total_percent ?? 0

export const templateRowCellClass = (status: TemplateStatus | undefined) =>
  status ? ROW_CELL_CLASS[status] : undefined

// Entries created by the admin bulk "Delete" action (RecycleBinBulk) have
// item_type 'bulk' and no item_name, so name and icon are resolved here from
// the desktops they contain.

interface RecycleBinNamedEntry {
  item_type?: string | null
  item_name?: string | null
  // List endpoint: names only, and `desktops` is a count.
  desktop_names?: string[] | null
  // Detail endpoint: the full desktop documents.
  desktops?: number | { name?: string | null; id?: string }[] | null
}

// How many desktop names are spelled out before collapsing into "and N more".
export const BULK_NAME_VISIBLE = 2

// Accepts both singular item types and the plural tab keys of the entry view.
function iconForType(itemType: string): string {
  switch (itemType) {
    case 'desktop':
    case 'desktops':
      return 'monitor-02'
    case 'deployment':
    case 'deployments':
      return 'layout-alt-04'
    case 'template':
    case 'templates':
      return 'colors'
    case 'storage':
    case 'storages':
      return 'save-02'
    case 'bulk':
      return 'layers-three-01'
    default:
      return 'colors'
  }
}

// Names of the desktops inside a bulk entry; empty for any other entry.
export function getRecycleBinBulkDesktopNames(entry: RecycleBinNamedEntry | null | undefined) {
  if (entry?.item_type !== 'bulk') return []
  if (Array.isArray(entry.desktop_names) && entry.desktop_names.length > 0) {
    return entry.desktop_names
  }
  if (Array.isArray(entry.desktops)) {
    return entry.desktops
      .map((desktop) => desktop?.name || desktop?.id || '')
      .filter((name) => name !== '')
  }
  return []
}

// Pass an entry to get the bulk-aware icon (a bulk of one desktop looks like a
// desktop), or an item type / tab key for the plain per-type icon.
export function getRecycleBinItemIcon(target: string | RecycleBinNamedEntry): string {
  if (typeof target === 'string') return iconForType(target)
  if (target?.item_type === 'bulk' && getRecycleBinBulkDesktopNames(target).length === 1) {
    return iconForType('desktop')
  }
  return iconForType(target?.item_type || '')
}

export function getRecycleBinItemName(
  entry: RecycleBinNamedEntry | null | undefined,
  t: (key: string, params?: Record<string, unknown>) => string
): string {
  if (entry?.item_name) return entry.item_name
  if (entry?.item_type !== 'bulk') return ''

  const names = getRecycleBinBulkDesktopNames(entry)
  if (names.length === 0) return t('views.recycle-bin.bulk-name')
  if (names.length <= BULK_NAME_VISIBLE) return names.join(', ')
  return t('views.recycle-bin.bulk-name-more', {
    names: names.slice(0, BULK_NAME_VISIBLE).join(', '),
    count: names.length - BULK_NAME_VISIBLE
  })
}

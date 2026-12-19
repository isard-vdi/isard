/**
 * WebSocket event payload types.
 *
 * These types describe the JSON payloads emitted by the v3 API's
 * RethinkDB changefeed threads (api/src/api/libv2/api_socketio_*.py).
 * They are NOT the same shape as the v4 API Pydantic models — the v3
 * backend applies its own parsing/mapping before emitting.
 *
 * All payloads arrive as JSON strings and must be JSON.parse()'d first.
 */

// ---------------------------------------------------------------------------
// Common
// ---------------------------------------------------------------------------

/** Minimal payload used for delete events */
export interface WsDeletePayload {
  id: string
}

// ---------------------------------------------------------------------------
// Desktops — emitted by DomainsThread via _parse_desktop()
//
// `bastion_target` is deliberately absent: it lives in the `targets` table,
// which the domains changefeed row does not carry, so the emitter omits the
// key rather than sending null over a shallow cache merge. Bastion state
// arrives through the `targets_*` events below.
// ---------------------------------------------------------------------------

export interface WsDesktopProgress {
  percentage?: number
  throughput_average?: string
  time_left?: string
  size?: string
}

export interface WsDesktopScheduled {
  shutdown: boolean
}

export interface WsDesktopPayload {
  id: string
  name: string
  state: string
  /** Canonical value; `state` is the apiv3 alias carrying the same string. */
  status: string
  type: 'persistent' | 'nonpersistent'
  template: string | null
  viewers: string[]
  icon: string
  image: Record<string, unknown> | null
  description: string
  ip: string | null
  progress: WsDesktopProgress | null
  editable: boolean
  scheduled: WsDesktopScheduled
  server: boolean | null
  accessed: number | null
  tag: string | null
  visible: boolean | null
  user: string
  user_name: string | null
  group: string
  group_name: string | null
  category: string
  category_name: string | null
  reservables: Record<string, string[]> | null
  interfaces: { id: string; mac?: string }[]
  current_action: string | null
  storage: (string | null)[]
  permissions: string[]
  needs_booking: boolean
  next_booking_start: string | null
  next_booking_end: string | null
  booking_id: string | false
}

// ---------------------------------------------------------------------------
// Desktops queue — emitted by apiv4 AdminNotifyService.notify_desktop_queue
// when a hypervisor reports queued desktop operations. Payload is a map of
// desktop_id → entry, where the entry's `position` is the user-visible queue
// position. See component/apiv4/src/api/services/admin/notify.py:34-61.
// ---------------------------------------------------------------------------

export interface WsDesktopsQueueEntry {
  desktop_id?: string
  position: number
  [key: string]: unknown
}

export type WsDesktopsQueuePayload = Record<string, WsDesktopsQueueEntry>

// ---------------------------------------------------------------------------
// Templates — emitted by DomainsThread (same _parse_desktop for
// /userspace, raw DB doc for /administrators)
// ---------------------------------------------------------------------------

/** Progress dict written by the storage worker's ``move()`` task during the
 *  rsync branch of the apiv4 template-creation chain. Mirrors the shape used
 *  by ``WsMediaProgress`` so the templates list can render the same kind of
 *  progress bar as the media list. */
export interface WsTemplateProgress {
  total_percent?: number
  received_percent?: number
}

/** Template payload on /userspace — same shape as desktop (kind != desktop)
 *  with two extras: ``status`` (e.g. ``CreatingTemplate`` while the chain
 *  runs, ``Stopped`` when finished) and ``progress`` (only present for
 *  templates currently being created). Both are also surfaced in the initial
 *  ``GET /items/templates`` response so the bar shows on first page load. */
export interface WsTemplatePayload extends WsDesktopPayload {
  status?: string
  progress?: WsTemplateProgress
}

// ---------------------------------------------------------------------------
// Deployments — emitted by DeploymentsThread
// ---------------------------------------------------------------------------

export interface WsDeploymentPayload {
  id: string
  name: string
  description?: string | null
  user: string
  co_owners: string[]
  visible: boolean
  tag_visible?: boolean
  /** Aliased to snake_case by DeploymentsHandler; absent on the payloads that
   *  come straight from the deployments row. */
  visible_desktops?: number
  started_desktops?: number
  total_desktops?: number
  [key: string]: unknown
}

// ---------------------------------------------------------------------------
// Deployment desktops — emitted by DesktopDomainHandler when a desktop
// belonging to a deployment (tag) changes. Payload is the result of
// DeploymentDesktopsProcessed._parse_deployment_desktop: a parsed desktop
// (same shape as WsDesktopPayload) enriched with deployment-scoped fields.
// ---------------------------------------------------------------------------

export interface WsDeploymentDesktopPayload extends WsDesktopPayload {
  viewer: Record<string, unknown> | false
  user_photo?: string | null
  group_name?: string | null
}

// ---------------------------------------------------------------------------
// Media — emitted by MediaThread
// ---------------------------------------------------------------------------

export interface WsMediaProgress {
  received: number
  total: number
  speed: number
  speed_download_average: number
  received_percent?: number
  total_percent?: number
  time_left?: string
}

/** ``{id, progress}`` on a ``*_progress`` event. The live download tick never
 *  reaches the row, so it arrives on an event of its own instead of on the
 *  row's ``_update``; handlers merge it into the row they already hold. */
export interface WsProgressPayload<T> {
  id: string
  progress: T
}

export interface WsMediaPayload {
  id: string
  name: string
  description: string
  user: string
  category: string
  status: string
  kind: string
  progress: WsMediaProgress
  editable?: boolean
  [key: string]: unknown
}

// ---------------------------------------------------------------------------
// Recycle Bin — emitted by RecycleBin class
// ---------------------------------------------------------------------------

/** add_recycle_bin: full entry with item counts */
export interface WsRecycleBinAddPayload {
  id: string
  desktops: number
  templates: number
  storages: number
  deployments: number
  categories: number
  groups: number
  users: number
  desktop_names?: string[]
  items_in_bin?: number
  [key: string]: unknown
}

/** update_recycle_bin / delete_recycle_bin: minimal status update */
export interface WsRecycleBinUpdatePayload {
  id: string
  status: string
}

// ---------------------------------------------------------------------------
// Bulk-spawn — emitted by Desktops.new_from_templateTh while a deployment's
// desktops are being created; brackets a long-running spawn so the UI can
// disable the deployment's "Recreate" action until the loop ends.
// ---------------------------------------------------------------------------

export interface WsBulkSpawnFailure {
  name?: string
  user_id?: string
  description_code?: string
}

export interface WsBulkSpawnPayload {
  deployment_id: string
  // Present on end_creating_desktops: the outcome of the bulk create so the UI
  // can warn about desktops that failed instead of showing an empty deployment.
  created?: number
  failed?: number
  failures?: WsBulkSpawnFailure[]
}

// ---------------------------------------------------------------------------
// Bookings / Plans — emitted by change-handler BookingsHandler /
// ResourcePlannerHandler.
// ---------------------------------------------------------------------------

export interface WsBookingPayload {
  id: string
  user_id: string
  item_id: string
  item_type: 'desktop' | 'deployment'
  title: string
  start: string
  end: string
  event_type: string
  editable: boolean
  [key: string]: unknown
}

export interface WsPlanPayload {
  id: string
  user_id: string
  item_id: string
  item_type: string
  subitem_id: string
  start: string
  end: string
  [key: string]: unknown
}

// ---------------------------------------------------------------------------
// Users — emitted by change-handler UsersHandler to /userspace room=user.id
// when the user's own record changes (e.g. email verified). Payload is the
// full user model. See component/change-handler/src/isardvdi_change_handler/handlers/users.py.
// ---------------------------------------------------------------------------

export interface WsUserDataPayload {
  id: string
  email?: string | null
  email_verified?: number | boolean | null
  [key: string]: unknown
}

// ---------------------------------------------------------------------------
// Personal user message — emitted by api_notify.notify_user / notify_desktop
// to /userspace room=user.id. Payload is { type, msg_code, params } where
// params can carry desktop-time-limit info (desktop_id, extend_enabled,
// extend_time, date) so the UI can offer an "extend" action.
// ---------------------------------------------------------------------------

export interface WsMessageParams {
  desktop_id?: string | null
  extend_enabled?: boolean
  extend_time?: number
  date?: string
  name?: string
  [key: string]: unknown
}

export interface WsMessagePayload {
  type: string | null
  msg_code: string
  params: WsMessageParams
}

// ---------------------------------------------------------------------------
// User migration — emitted by change-handler UsersMigrationsHandler to
// /userspace room=target_user as the import progresses. Payload is the full
// users_migrations record: `status` walks exported → imported → migrating →
// migrated|failed, and each `migrated_<kind>` flag flips true (or its
// `migrated_<kind>_error` is set) as that resource type finishes.
// See component/change-handler/src/isardvdi_change_handler/handlers/users_migrations.py.
// ---------------------------------------------------------------------------

export interface WsUserMigrationPayload {
  id: string
  origin_user?: string
  target_user?: string
  status: string
  migrated_items?: {
    desktops?: string[]
    templates?: string[]
    media?: string[]
    deployments?: string[]
  }
  migrated_desktops?: boolean | null
  migrated_desktops_error?: string | null
  migrated_templates?: boolean | null
  migrated_templates_error?: string | null
  migrated_media?: boolean | null
  migrated_media_error?: string | null
  migrated_deployments?: boolean | null
  migrated_deployments_error?: string | null
  [key: string]: unknown
}

// ---------------------------------------------------------------------------
// Shared-deployment desktop start/stop — emitted by DesktopDomainHandler
// when a participant desktop in a shared deployment crosses the started
// boundary. Payload is the deployment id (i.e. desktop.tag).
// See component/change-handler/src/isardvdi_change_handler/handlers/domains.py:405-415.
// ---------------------------------------------------------------------------

export interface WsSharedDeploymentDesktopPayload {
  id: string
}

// ---------------------------------------------------------------------------
// Bastion targets — emitted by TargetsHandler with the raw `targets` row.
// The delete frame carries the *target* id, not the desktop id.
// See component/change-handler/src/isardvdi_change_handler/handlers/targets.py.
// ---------------------------------------------------------------------------

export interface WsTargetHttp {
  enabled?: boolean
  http_port?: number
  https_port?: number
  proxy_protocol?: boolean
}

export interface WsTargetSsh {
  enabled?: boolean
  port?: number
  authorized_keys?: (string | null)[]
}

export interface WsTargetPayload {
  id: string
  desktop_id: string
  user_id: string
  http: WsTargetHttp
  ssh: WsTargetSsh
  domains?: string[]
}

// ---------------------------------------------------------------------------
// Event name → payload type mapping
// ---------------------------------------------------------------------------

// Tasks — emitted by the change-handler feedback when a user's task runs or ends

export interface WsTaskPayload {
  id: string
  task?: string
  status?: string
  progress?: number
  storage_id?: string | null
  effective_position?: number | null
  eta_seconds?: number | null
  stranded?: boolean | null
}

export interface WsEventMap {
  desktop_add: WsDesktopPayload
  desktop_update: WsDesktopPayload
  desktop_delete: WsDeletePayload
  desktops_queue: WsDesktopsQueuePayload
  desktop_progress: WsProgressPayload<WsDesktopProgress>

  targets_add: WsTargetPayload
  targets_update: WsTargetPayload
  targets_delete: WsDeletePayload

  template_add: WsTemplatePayload
  template_update: WsTemplatePayload
  template_delete: WsDeletePayload
  template_progress: WsProgressPayload<WsTemplateProgress>

  deployment_add: WsDeploymentPayload
  deployment_update: WsDeploymentPayload
  deployment_delete: WsDeletePayload

  deploymentdesktop_add: WsDeploymentDesktopPayload
  deploymentdesktop_update: WsDeploymentDesktopPayload
  deploymentdesktop_delete: WsDeletePayload
  deployments_update: WsDeploymentPayload

  media_add: WsMediaPayload
  media_update: WsMediaPayload
  media_delete: WsDeletePayload
  media_progress: WsProgressPayload<WsMediaProgress>

  add_recycle_bin: WsRecycleBinAddPayload
  update_recycle_bin: WsRecycleBinUpdatePayload
  delete_recycle_bin: WsRecycleBinUpdatePayload

  creating_desktops: WsBulkSpawnPayload
  end_creating_desktops: WsBulkSpawnPayload

  bookingitem_add: WsBookingPayload
  bookingitem_update: WsBookingPayload
  bookingitem_delete: WsDeletePayload

  plan_add: WsPlanPayload
  plan_update: WsPlanPayload
  plan_delete: WsPlanPayload

  users_data: WsUserDataPayload
  users_delete: WsDeletePayload

  user_migration_data: WsUserMigrationPayload

  shared_deployment_desktop_start: WsSharedDeploymentDesktopPayload
  shared_deployment_desktop_stop: WsSharedDeploymentDesktopPayload

  msg: WsMessagePayload

  task: WsTaskPayload
}

export type WsEventName = keyof WsEventMap

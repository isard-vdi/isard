import { expect } from '@playwright/test'
import { outcome, type ApiSession } from './api'
import {
  addReservableItem,
  adminAllowedUpdate,
  adminTableInsert,
  adminTableUpdate,
  createBookingEvent,
  createDeployment,
  createDesktop,
  createPlan,
  deleteBookingEvent,
  deleteDeployment,
  deleteDesktop,
  deletePlan,
  deletePriority,
  deleteReservableItem,
  enableReservableSubitem,
  getBookingPriorityDeployment,
  getBookingPriorityDesktop,
  getDomainsAllowedReservables,
  getItemPlannings,
  getUserAllowedTemplatesFlat,
  listAllPlans
} from '../../src/gen/oas/apiv4/sdk.gen'
import type {
  CreateDeploymentRequest,
  CreateDesktopRequest,
  PlanningItem
} from '../../src/gen/oas/apiv4/types.gen'

type Json = Record<string, unknown>
type Cleanup = () => Promise<unknown>

export interface PriorityRule {
  /** Priority number: a booking is overridable by users whose rule has a strictly higher one. */
  priority: number
  forbidTime: number
  maxTime: number
  maxItems: number
  /** Users the rule applies to. Never `roles`: other workers' users share those. */
  userIds: string[]
}

export interface Allowed {
  roles: string[] | false
  users: string[] | false
}

export interface GpuProfile {
  gpuId: string
  name: string
  vgpuId: string
  ruleId: string
}

const DAY = 86_400_000
const PLAN_ROUNDING = 5 * 60_000

// Browser VNC only: a template that offers RDP is refused unless the desktop has wireguard.
const VIEWERS = { viewers: { browser_vnc: { options: null } } }

const idOf = (body: unknown): string => {
  if (typeof body === 'string') return body
  const id = (body as { id?: unknown; generated_keys?: unknown[] } | null)?.id
  const key = (body as { generated_keys?: unknown[] } | null)?.generated_keys?.[0]
  const found = id ?? key
  if (typeof found !== 'string') throw new Error(`No id in ${JSON.stringify(body)}`)
  return found
}

/**
 * Seeds and tears down what one test needs. Every name carries `tag`, unique per test, and the
 * cleanups run in reverse creation order (bookings, then desktops, then plans, then the GPU).
 */
export class BookingWorld {
  private readonly cleanups: Cleanup[] = []
  private counter = 0

  constructor(
    readonly tag: string,
    readonly admin: ApiSession
  ) {}

  private later(cleanup: Cleanup) {
    this.cleanups.push(cleanup)
  }

  async dispose(): Promise<void> {
    for (const cleanup of this.cleanups.reverse()) {
      await cleanup().catch(() => undefined)
    }
  }

  /** A GPU card with one enabled profile governed by its own rules. `rules` is empty for none. */
  async gpuProfile(options: {
    model?: string
    profile?: string
    rules: PriorityRule[]
    allowed: Allowed
  }): Promise<GpuProfile> {
    const model = options.model ?? 'NVIDIA-L40S'
    const ruleId = `e2e-${this.tag}-rule${this.counter + 1}`
    const vgpuId = `${model}-${options.profile ?? '8Q'}~e2e${this.tag}n${++this.counter}`.replace(
      /[^\w~-]/g,
      ''
    )
    const { sdk } = this.admin
    const name = `e2e ${this.tag} ${this.counter}`
    const gpu = await addReservableItem({
      client: sdk,
      path: { reservable_type: 'gpus' },
      body: { name, bookable: model, description: 'e2e booking view test card' }
    })
    const gpuId = idOf(gpu.data)
    this.later(() =>
      deleteReservableItem({
        client: sdk,
        path: { reservable_type: 'gpus', item_id: gpuId }
      })
    )
    this.later(() => this.dropPlans(gpuId))

    await enableReservableSubitem({
      client: sdk,
      path: { reservable_type: 'gpus', item_id: gpuId, subitem_id: vgpuId },
      body: { enabled: true }
    })
    const allowed = { categories: false, groups: false, ...options.allowed }
    await adminAllowedUpdate({
      client: sdk,
      path: { table: 'reservables_vgpus' },
      body: { id: vgpuId, allowed }
    })
    for (const [index, rule] of options.rules.entries()) {
      const id = `${ruleId}-${index}`
      await adminTableInsert({
        client: sdk,
        path: { table: 'bookings_priority' },
        body: {
          id,
          rule_id: ruleId,
          name: id,
          description: 'e2e booking view test rule',
          priority: rule.priority,
          forbid_time: rule.forbidTime,
          max_time: rule.maxTime,
          max_items: rule.maxItems,
          allowed: { roles: false, categories: false, groups: false, users: rule.userIds }
        }
      })
      this.later(() => deletePriority({ client: sdk, path: { priority_id: id } }))
    }
    await adminTableUpdate({
      client: sdk,
      path: { table: 'reservables_vgpus' },
      body: { id: vgpuId, priority_id: ruleId }
    })
    return { gpuId, name, vgpuId, ruleId }
  }

  /** A window in which the profile can be booked. Returns the plan's id. */
  async plan(gpu: GpuProfile, start: Date, end: Date): Promise<string> {
    await createPlan({
      client: this.admin.sdk,
      body: {
        item_type: 'gpus',
        item_id: gpu.gpuId,
        subitem_id: gpu.vgpuId,
        start: start.toISOString(),
        end: end.toISOString()
      }
    })
    const stored = Math.ceil(start.getTime() / PLAN_ROUNDING) * PLAN_ROUNDING
    const plan = (await this.plans(gpu)).find((p) => new Date(p.start).getTime() === stored)
    if (!plan)
      throw new Error(`No plan of ${gpu.gpuId} starts at ${new Date(stored).toISOString()}`)
    return plan.id
  }

  /** The card's plans from two days ago to a year ahead, as the planning page reads them. */
  async plans(gpu: GpuProfile): Promise<PlanningItem[]> {
    const now = Date.now()
    const { data } = await getItemPlannings({
      client: this.admin.sdk,
      path: { reservable_item_id: gpu.gpuId },
      query: {
        start: new Date(now - 2 * DAY).toISOString(),
        end: new Date(now + 400 * DAY).toISOString()
      }
    })
    return data?.plannings ?? []
  }

  /** Deletes every plan of a card, including those the pages under test created. */
  private async dropPlans(gpuId: string) {
    const { sdk } = this.admin
    const plans = await listAllPlans({ client: sdk })
    for (const plan of (plans.data as Json[]) ?? []) {
      if (plan.item_id === gpuId && typeof plan.id === 'string') {
        await deletePlan({ client: sdk, path: { plan_id: plan.id } })
      }
    }
  }

  private async template(owner: ApiSession): Promise<string> {
    const list = (await getUserAllowedTemplatesFlat({ client: owner.sdk, path: { kind: 'all' } }))
      .data as Json[]
    const first = list?.[0]?.id
    if (typeof first !== 'string') throw new Error('The account can use no template')
    return first
  }

  async desktop(owner: ApiSession, name: string, gpu?: GpuProfile | GpuProfile[]): Promise<string> {
    const body: CreateDesktopRequest = {
      template_id: await this.template(owner),
      name: `e2e ${this.tag} ${name}`,
      description: 'e2e booking view test desktop',
      persistent: true,
      guest_properties: VIEWERS
    }
    if (gpu) {
      await this.visibleTo(owner, [gpu].flat())
      body.reservables = { vgpus: [gpu].flat().map((profile) => profile.vgpuId) }
    }
    // The API creates the desktop without the GPU when the user's allowed list is still stale.
    for (let attempt = 1; ; attempt++) {
      const id = idOf((await createDesktop({ client: owner.sdk, body })).data)
      this.later(() => this.removeDesktop(owner, id))
      if (!gpu) return id
      const priority = await outcome(
        getBookingPriorityDesktop({ client: owner.sdk, path: { item_id: id } }),
        [428]
      )
      if (priority.status === 200) return id
      if (attempt === 3) {
        throw new Error(`the desktop ${id} has no GPU profile: ${JSON.stringify(priority.body)}`)
      }
      await this.removeDesktop(owner, id)
    }
  }

  /** A desktop that is still being created answers busy to its deletion. */
  private async removeDesktop(owner: ApiSession, id: string) {
    await expect(async () => {
      const response = await outcome(
        deleteDesktop({ client: owner.sdk, path: { desktop_id: id } }),
        [404, 428]
      )
      expect(response.status).not.toBe(428)
    }).toPass({ timeout: 30_000 })
  }

  async deployment(
    owner: ApiSession,
    name: string,
    allowedUserIds: string[],
    gpu?: GpuProfile,
    coOwnerIds: string[] = []
  ): Promise<string> {
    const desktop: CreateDesktopRequest = {
      template_id: await this.template(owner),
      name: `e2e ${this.tag} ${name}`,
      description: 'e2e booking view test deployment',
      persistent: true,
      guest_properties: VIEWERS,
      // The template's VGA video is not allowed to every role that can be given the deployment.
      hardware: { videos: ['default'] }
    }
    if (gpu) {
      await this.visibleTo(owner, [gpu])
      desktop.reservables = { vgpus: [gpu.vgpuId] }
    }
    const payload: CreateDeploymentRequest = {
      name: `e2e ${this.tag} ${name}`,
      description: 'e2e booking view test deployment',
      allowed: { groups: false, users: allowedUserIds },
      create_owner_desktop: true,
      visible: true,
      co_owners: coOwnerIds,
      user_permissions: [],
      desktops: [desktop],
      resources: []
    }
    let created: unknown = null
    // The API refuses a GPU the user is not yet allowed to use, for a moment after it is allowed.
    await expect(async () => {
      const response = await outcome(createDeployment({ client: owner.sdk, body: payload }), [400])
      expect(response.status, JSON.stringify(response.body)).toBeLessThan(300)
      created = response.body
    }).toPass({ timeout: 15_000 })
    const id = idOf(created)
    this.later(() => deleteDeployment({ client: owner.sdk, path: { deployment_id: id } }))
    if (gpu) await this.bookable(owner, 'deployment', id)
    return id
  }

  /** The API drops a GPU the user is not yet allowed to see: wait until the user sees it. */
  private async visibleTo(owner: ApiSession, gpus: GpuProfile[]) {
    await expect(async () => {
      const allowed = JSON.stringify(
        (await getDomainsAllowedReservables({ client: owner.sdk })).data
      )
      for (const { vgpuId } of gpus)
        expect(allowed, `${vgpuId} is not allowed to the user yet`).toContain(vgpuId)
    }).toPass({ timeout: 15_000 })
  }

  /** Waits until the API sees the GPU profile on the item: a booking needs it. */
  private async bookable(owner: ApiSession, type: 'desktop' | 'deployment', id: string) {
    await expect(async () => {
      const priority = type === 'desktop' ? getBookingPriorityDesktop : getBookingPriorityDeployment
      const response = await outcome(priority({ client: owner.sdk, path: { item_id: id } }), [428])
      expect(
        response.status,
        `the ${type} ${id} has no GPU profile: ${JSON.stringify(response.body)}`
      ).toBe(200)
    }).toPass({ timeout: 15_000 })
  }

  async booking(
    owner: ApiSession,
    type: 'desktop' | 'deployment',
    itemId: string,
    start: Date,
    end: Date,
    title: string
  ): Promise<string> {
    return this.createBooking(owner, { type, itemId, start, end, title })
  }

  /** A desktop booking that starts now: the server ignores the start of the body. */
  async bookingNow(
    owner: ApiSession,
    itemId: string,
    minutes: number,
    title: string
  ): Promise<string> {
    const start = new Date()
    const end = new Date(start.getTime() + minutes * 60_000)
    return this.createBooking(owner, { type: 'desktop', itemId, start, end, title, now: true })
  }

  private async createBooking(
    owner: ApiSession,
    booking: {
      type: 'desktop' | 'deployment'
      itemId: string
      start: Date
      end: Date
      title: string
      now?: boolean
    }
  ): Promise<string> {
    const response = await createBookingEvent({
      client: owner.sdk,
      body: {
        item_id: booking.itemId,
        item_type: booking.type,
        start: booking.start.toISOString(),
        end: booking.end.toISOString(),
        title: `e2e ${this.tag} ${booking.title}`,
        now: booking.now
      }
    })
    const id = idOf(response.data)
    this.later(() => deleteBookingEvent({ client: owner.sdk, path: { booking_id: id } }))
    return id
  }
}

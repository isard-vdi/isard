import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { nextTick, reactive } from 'vue'

import { Scheduler, computeRange, toDate, type SchedulerEvent } from '@/components/scheduler'
import { toast } from '@/components/ui/toast'
import { i18n } from '@/lib/i18n'
import { formatAsDate, formatAsTime } from '@/lib/booking/date-utils'

const router = vi.hoisted(() => ({
  options: { history: { state: { back: null } } },
  push: vi.fn()
}))
const PENDING = vi.hoisted(() => Symbol('pending'))
const route = vi.hoisted(() => ({ params: { type: 'desktop', id: 'd1' } }))
const api = vi.hoisted(() => ({
  responses: {} as Record<string, unknown>,
  calls: [] as string[],
  posts: [] as { url: string; body: unknown }[],
  postResult: undefined as unknown,
  deletes: [] as { url: string; path: unknown }[],
  deleteResult: undefined as unknown,
  puts: [] as { url: string; path: unknown; body: unknown }[],
  putResult: undefined as unknown
}))
const me = vi.hoisted(() => ({ user: { user_id: 'me', role_id: 'advanced' } }))

vi.mock('@/stores/auth', () => ({ useAuthStore: () => me }))

vi.mock('@/components/ui/toast', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() }
}))

vi.mock('vue-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRoute: () => route,
  useRouter: () => router
}))

vi.mock('@/gen/oas/apiv4/client.gen', () => ({
  client: {
    get: vi.fn(async ({ url }: { url: string }) => {
      api.calls.push(url)
      const response = api.responses[url]
      if (response === PENDING) return new Promise(() => undefined)
      if (
        response instanceof Error ||
        (response as { description_code?: string } | undefined)?.description_code
      ) {
        throw response
      }
      return { data: response, error: undefined }
    }),
    post: vi.fn(async ({ url, body }: { url: string; body: unknown }) => {
      api.posts.push({ url, body })
      if (api.postResult) throw api.postResult
      return { data: { id: 'new' }, error: undefined }
    }),
    delete: vi.fn(async ({ url, path }: { url: string; path: unknown }) => {
      api.deletes.push({ url, path })
      if (api.deleteResult) throw api.deleteResult
      return { data: undefined, error: undefined }
    }),
    put: vi.fn(async ({ url, path, body }: { url: string; path: unknown; body: unknown }) => {
      api.puts.push({ url, path, body })
      if (api.putResult) throw api.putResult
      return { data: {}, error: undefined }
    }),
    getConfig: () => ({ baseUrl: 'http://test' })
  }
}))

import BookingView from './BookingView.vue'

afterEach(() => document.body.replaceChildren())
enableAutoUnmount(afterEach)

const URL = {
  desktopBookings: '/api/v4/item/booking/get-desktop/{item_id}',
  deploymentBookings: '/api/v4/item/booking/get-deployment/{item_id}',
  desktopPriority: '/api/v4/items/bookings/get-priority-desktop/{item_id}',
  deploymentPriority: '/api/v4/items/bookings/get-priority-deployment/{item_id}',
  desktops: '/api/v4/items/desktops',
  deployments: '/api/v4/items/deployments',
  hardware: '/api/v4/item/user/get-allowed-hardware'
}

const NOW = new Date('2026-06-15T08:00:00Z')

// The server punches the item's own bookings out of its availability: a 10-11 booking inside an
// 08-14 plan comes back as the 08-10 and 11-14 windows.
const booking = {
  id: 'bk1',
  item_id: 'd1',
  item_type: 'desktop',
  title: 'Lab session',
  start: '2026-06-15T10:00+0000',
  end: '2026-06-15T11:00+0000',
  event_type: 'event',
  user_id: 'me',
  units: 1
}
const morning = {
  start: '2026-06-15T08:00:00Z',
  end: '2026-06-15T10:00:00Z',
  event_type: 'available',
  units: 'Enough'
}
const noon = {
  start: '2026-06-15T11:00+0000',
  end: '2026-06-15T14:00+0000',
  event_type: 'available',
  units: 1
}
const overridable = {
  start: '2026-06-16T09:00+0000',
  end: '2026-06-16T12:00+0000',
  event_type: 'overridable',
  units: 2
}
const priority = { forbid_time: 30, max_time: 120, max_items: 2, name: 'GPU desktop', priority: {} }
const noGpuProfile = { error: 'precondition_required', description_code: 'no_reservables' }
const nextBookingOf = (id: string, start: string, end: string) => ({
  id,
  needs_booking: true,
  next_booking_start: start,
  next_booking_end: end
})

const parse = (value: string) => new Date(value.replace(/([+-]\d{2})(\d{2})$/, '$1:$2'))
const localRange = (start: string, end: string) => {
  const format = new Intl.DateTimeFormat('en-US', { hour: '2-digit', minute: '2-digit' })
  return `${format.format(parse(start))} – ${format.format(parse(end))}`
}

function serve(overrides: Partial<Record<keyof typeof URL, unknown>> = {}) {
  const responses: Record<keyof typeof URL, unknown> = {
    desktopBookings: [booking, morning, noon, overridable],
    deploymentBookings: [morning],
    desktopPriority: priority,
    deploymentPriority: { ...priority, name: 'GPU lab' },
    desktops: {
      desktops: [nextBookingOf('d1', '2026-06-16T10:00:00Z', '2026-06-16T12:00:00Z')]
    },
    deployments: { deployments: [] },
    hardware: { reservables: { vgpus: [{ id: 'NVIDIA-A40-1Q', name: 'GPU NVIDIA A40 1024' }] } },
    ...overrides
  }
  api.responses = Object.fromEntries(
    Object.entries(responses).map(([key, value]) => [URL[key as keyof typeof URL], value])
  )
}

async function mountView(type: 'desktop' | 'deployment' = 'desktop', id = 'd1') {
  route.params = reactive({ type, id })
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = mount(BookingView, {
    global: {
      plugins: [i18n, [VueQueryPlugin, { queryClient }]],
      // Its tooltip needs the provider the app wraps everything in.
      stubs: { RouterLink: RouterLinkStub, CopyIcon: true }
    },
    attachTo: document.body
  })
  await flushPromises()
  await nextTick()
  return wrapper
}

type Wrapper = Awaited<ReturnType<typeof mountView>>

const eventTexts = (wrapper: Wrapper, selector = '') =>
  wrapper.findAll(`[data-slot="scheduler-event"]${selector}`).map((event) =>
    Array.from(event.find('[data-slot="scheduler-event-text"]').element.children)
      .map((part) => part.textContent?.trim())
      .filter(Boolean)
      .join(' ')
  )

const switchView = async (wrapper: Wrapper, name: string) => {
  const button = wrapper
    .findAll('[data-slot="scheduler"] button')
    .find((candidate) => candidate.text() === name)
  if (!button) throw new Error(`missing the ${name} view button`)
  await button.trigger('click')
  await flushPromises()
}

const statusText = (wrapper: Wrapper) => wrapper.find('[data-slot="booking-status-next"]').text()

describe('BookingView', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(NOW)
    i18n.global.locale.value = 'en-US'
    me.user = { user_id: 'me', role_id: 'advanced' }
    api.calls = []
    vi.mocked(toast.error).mockClear()
    vi.mocked(toast.success).mockClear()
    vi.mocked(toast.warning).mockClear()
    api.posts = []
    api.postResult = undefined
    api.deletes = []
    api.deleteResult = undefined
    api.puts = []
    api.putResult = undefined
    serve()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it("shows the desktop's bookings and plan windows at their local times", async () => {
    const wrapper = await mountView()

    expect(eventTexts(wrapper, ':not([data-background])')).toEqual([
      `Lab session ${localRange(booking.start, booking.end)}`
    ])
    const background = eventTexts(wrapper, '[data-background]')
    expect(background).toContain(`Available ${localRange(morning.start, morning.end)}`)
    expect(background).toContain(`Available ${localRange(noon.start, noon.end)}`)
    expect(background).toContain(`Overridable ${localRange(overridable.start, overridable.end)}`)
    expect(wrapper.find('h2').text()).toBe('GPU desktop')
  })

  it.each(['Week', 'Day'])('shows the whole day in the %s view', async (name) => {
    const wrapper = await mountView()
    await switchView(wrapper, name)

    const hours = wrapper.findAll('[data-slot="scheduler-time-axis-cell"]').map((h) => h.text())
    expect(hours).toHaveLength(24)
    expect(hours[0]).toBe('12:00 AM')
    expect(hours[23]).toBe('11:00 PM')
  })

  it.each([
    ['Week', 'scheduler-week-view'],
    ['Day', 'scheduler-day-view']
  ])('opens the %s view scrolled to the 06:00 row', async (name, slot) => {
    const HOUR_PX = 40
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement
    ) {
      const index = Array.from(this.parentElement?.children ?? []).indexOf(this)
      const top = this.dataset.slot === 'scheduler-time-axis-cell' ? index * HOUR_PX : 0
      return { top, bottom: top + HOUR_PX, height: HOUR_PX } as DOMRect
    })
    const wrapper = await mountView()
    await switchView(wrapper, name)

    expect((wrapper.find(`[data-slot="${slot}"]`).element as HTMLElement).scrollTop).toBe(
      6 * HOUR_PX
    )
  })

  it('shows a booking before 06:00 in the week view', async () => {
    const early = {
      ...booking,
      start: new Date(2026, 5, 16, 2).toISOString(),
      end: new Date(2026, 5, 16, 4).toISOString()
    }
    serve({ desktopBookings: [early] })
    const wrapper = await mountView()

    expect(eventTexts(wrapper, ':not([data-background])')).toEqual([
      `Lab session ${localRange(early.start, early.end)}`
    ])
  })

  it("loads a deployment's calendar from the deployment endpoints", async () => {
    serve({
      deployments: {
        deployments: [nextBookingOf('dep1', '2026-06-16T10:00:00Z', '2026-06-16T12:00:00Z')]
      }
    })
    const wrapper = await mountView('deployment', 'dep1')

    expect(api.calls).toContain(URL.deploymentBookings)
    expect(api.calls).toContain(URL.deploymentPriority)
    expect(api.calls).not.toContain(URL.desktopBookings)
    expect(api.calls).not.toContain(URL.desktops)
    expect(wrapper.find('h2').text()).toBe('GPU lab')
    expect(eventTexts(wrapper, '[data-background]')).toContain(
      `Available ${localRange(morning.start, morning.end)}`
    )
    expect(statusText(wrapper)).toContain('Next booking')
  })

  const itemVisual = (wrapper: Wrapper) =>
    ['desktop', 'deployment', 'unknown'].filter((kind) =>
      wrapper.find(`[data-slot="booking-item-${kind}"]`).exists()
    )

  const itemTypeText = (wrapper: Wrapper) => wrapper.find('[data-slot="booking-item-type"]').text()

  it("shows the desktop's kind and image next to its name", async () => {
    const image = { id: 'i1', type: 'user', url: '/img/d1.png' }
    serve({ desktops: { desktops: [{ id: 'd1', type: 'persistent', image }] } })
    const wrapper = await mountView()

    expect(itemVisual(wrapper)).toEqual(['desktop'])
    expect(itemTypeText(wrapper)).toBe('Desktop')
    expect(wrapper.find('[data-slot="booking-item-desktop"] img').attributes('src')).toBe(image.url)
  })

  it("shows the deployment's image next to its name", async () => {
    const image = { id: 'i1', type: 'user', url: '/img/dep1.png' }
    serve({ deployments: { deployments: [{ id: 'dep1', image, total_users: 20 }] } })
    const wrapper = await mountView('deployment', 'dep1')

    expect(itemVisual(wrapper)).toEqual(['deployment'])
    expect(wrapper.find('[data-slot="booking-item-deployment"] img').attributes('src')).toBe(
      image.url
    )
    expect(itemTypeText(wrapper)).toBe('Deployment · 20 users')
  })

  it.each([
    ['desktop', 'bg-gray-warm-200', 'Desktop'],
    ['deployment', 'bg-secondary-2-300', 'Deployment']
  ] as const)(
    "shows an icon in its type's colour for someone else's %s",
    async (type, background, label) => {
      serve({ desktops: { desktops: [] }, deployments: { deployments: [] } })
      const wrapper = await mountView(type, 'x1')

      expect(itemVisual(wrapper)).toEqual(['unknown'])
      expect(wrapper.find('[data-slot="booking-item-unknown"]').classes()).toContain(background)
      expect(itemTypeText(wrapper)).toBe(label)
      expect(wrapper.find('h2').text()).not.toBe('')
    }
  )

  it.each([
    ['deployment', 'dep1', 'deployment'],
    ['deployment', 'x1', 'unknown'],
    ['desktop', 'x1', 'unknown']
  ] as const)('copies the id of the %s %s from its context menu', async (type, id, kind) => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } })
    serve({ deployments: { deployments: [{ id: 'dep1', total_users: 1 }] } })
    const wrapper = await mountView(type, id)

    await wrapper.find(`[data-slot="booking-item-${kind}"]`).trigger('contextmenu')
    await flushPromises()
    const option = Array.from(document.querySelectorAll<HTMLElement>('[role="menuitem"]')).find(
      (candidate) => candidate.textContent?.trim() === 'Copy ID'
    )
    option?.click()
    await flushPromises()

    expect(writeText).toHaveBeenCalledWith(id)
    vi.unstubAllGlobals()
  })

  it("links a deployment's name to its page, but not a desktop's", async () => {
    const deployment = await mountView('deployment', 'x1')
    const link = deployment.find('h2').findComponent(RouterLinkStub)
    expect(link.text()).toBe('GPU lab')
    expect(link.props('to')).toEqual({ name: 'deployment', params: { deploymentId: 'x1' } })

    const desktop = await mountView('desktop', 'x1')
    expect(desktop.find('h2').text()).toBe('GPU desktop')
    expect(desktop.find('h2').findComponent(RouterLinkStub).exists()).toBe(false)
  })

  it.each([
    ['desktop', 'desktops'],
    ['deployment', 'deployments']
  ] as const)('goes back from a %s opened by its URL to the %s', async (type, name) => {
    const wrapper = await mountView(type, 'x1')
    const button = wrapper.findAll('button').find((b) => b.text() === 'Go back')
    await button?.trigger('click')
    expect(router.push).toHaveBeenLastCalledWith({ name })
  })

  describe('the GPUs of the item', () => {
    const gpus = (wrapper: Wrapper) => wrapper.find('[data-slot="booking-item-gpus"]')
    const withProfiles = (...ids: string[]) => ({
      ...priority,
      priority: Object.fromEntries(ids.map((id) => [id, 1]))
    })

    it.each([
      ['desktop', 'desktopPriority'],
      ['deployment', 'deploymentPriority']
    ] as const)('shows the name of the GPU of a %s', async (type, response) => {
      serve({ [response]: withProfiles('NVIDIA-A40-1Q') })
      const wrapper = await mountView(type, 'x1')

      expect(gpus(wrapper).text()).toContain('GPU NVIDIA A40 1024')
      expect(gpus(wrapper).text()).not.toContain('+')
    })

    it('counts the GPUs after the first and lists them all for screen readers', async () => {
      serve({ desktopPriority: withProfiles('NVIDIA-A40-1Q', 'NVIDIA-T4-2Q', 'NVIDIA-T4-4Q') })
      const wrapper = await mountView()

      expect(gpus(wrapper).text()).toContain('+2')
      // The user is not allowed the last two, so they come without a name.
      expect(gpus(wrapper).find('.sr-only').text()).toBe(
        'GPU NVIDIA A40 1024, NVIDIA-T4-2Q, NVIDIA-T4-4Q'
      )
    })

    it('pairs each GPU with its profile in the tooltip', async () => {
      serve({ desktopPriority: withProfiles('NVIDIA-A40-1Q', 'NVIDIA-T4-2Q') })
      const wrapper = await mountView()

      await gpus(wrapper).trigger('focus')
      await flushPromises()

      expect(document.querySelector('[role="tooltip"]')?.textContent).toContain(
        'GPU NVIDIA A40 1024 · NVIDIA-A40-1Q\nNVIDIA-T4-2Q'
      )
    })

    it('shows the profile id when the names cannot be loaded', async () => {
      serve({
        desktopPriority: withProfiles('NVIDIA-A40-1Q'),
        hardware: new TypeError('Failed to fetch')
      })
      const wrapper = await mountView()

      expect(gpus(wrapper).text()).toContain('NVIDIA-A40-1Q')
    })
  })

  it('covers exactly the time between the plan windows with unavailable cards', async () => {
    const wrapper = await mountView()

    const week = computeRange('week', NOW)
    const gaps = (wrapper.findComponent(Scheduler).props('events') as SchedulerEvent[])
      .filter((event) => event.variant === 'destructive')
      .map((event) => [toDate(event.start).getTime(), toDate(event.end).getTime()])
    expect(gaps).toEqual(
      [
        [week.start, parse(morning.start)],
        [parse(morning.end), parse(noon.start)],
        [parse(noon.end), parse(overridable.start)],
        [parse(overridable.end), week.end]
      ].map(([start, end]) => [start.getTime(), end.getTime()])
    )
  })

  it('marks every day as unavailable on dates without a window', async () => {
    serve({ desktopBookings: [booking] })
    const wrapper = await mountView()

    expect(eventTexts(wrapper, '[data-variant="destructive"]')).toHaveLength(7)
    expect(eventTexts(wrapper, ':not([data-background])')).toHaveLength(1)
  })

  it('marks a full plan as fully booked', async () => {
    const full = { ...morning, event_type: 'unavailable', units: 0 }
    serve({ desktopBookings: [booking, full] })
    const wrapper = await mountView()

    expect(eventTexts(wrapper, '[data-variant="destructive"]')).toContain(
      `Fully booked ${localRange(full.start, full.end)}`
    )
  })

  it('marks every day as unavailable when the only windows lie outside the dates shown', async () => {
    const farAway = { ...morning, start: '2400-12-22T20:00:00Z', end: '2400-12-22T21:00:00Z' }
    serve({ desktopBookings: [booking, farAway] })
    const wrapper = await mountView()

    expect(eventTexts(wrapper, '[data-variant="destructive"]')).toHaveLength(7)
  })

  it("shows the item's booking limits", async () => {
    const wrapper = await mountView()

    const limits = wrapper.find('[data-slot="booking-status-limits"]').text()
    expect(limits).toContain('Book 30 min in advance')
    expect(limits).toContain('Book at least 30 min before the start time.')
    expect(limits).toContain('Max. 2 h')
    expect(limits).toContain('Each booking can last up to 2 h.')
    expect(limits).toContain('Max. 2 bookings')
    expect(limits).toContain(
      'You can have up to 2 upcoming bookings across all your desktops and deployments.'
    )
  })

  it('leaves out the limits that are not set', async () => {
    serve({
      desktopPriority: { ...priority, forbid_time: 0, max_time: 999999, max_items: 2 }
    })
    const wrapper = await mountView()

    const limits = wrapper.findAll('[data-slot="booking-status-limits"] li')
    expect(limits).toHaveLength(1)
    expect(limits[0].text()).toContain('Max. 2 bookings')
  })

  it('shows no limits at all when none is set', async () => {
    serve({
      desktopPriority: { ...priority, forbid_time: 0, max_time: 999999, max_items: 999999 }
    })
    const wrapper = await mountView()

    expect(wrapper.find('[data-slot="booking-status-limits"]').exists()).toBe(false)
    expect(wrapper.find('[data-slot="booking-status-next"]').exists()).toBe(true)
  })

  it('keeps a maximum of 0, which forbids booking', async () => {
    serve({ desktopPriority: { ...priority, forbid_time: 0, max_time: 0, max_items: 0 } })
    const wrapper = await mountView()

    const limits = wrapper.find('[data-slot="booking-status-limits"]').text()
    expect(limits).toContain('Max. 0 min')
    expect(limits).toContain('Max. 0 bookings')
  })

  it("shows the desktop's next booking in the status bar", async () => {
    const wrapper = await mountView()

    expect(statusText(wrapper)).toContain('Next booking')
  })

  it('shows when the booking in progress ends', async () => {
    serve({
      desktops: { desktops: [nextBookingOf('d1', '2026-06-15T07:00:00Z', '2026-06-15T09:00:00Z')] }
    })
    const wrapper = await mountView()

    expect(statusText(wrapper)).toContain('Booking ends')
  })

  it('moves from the next booking to the one in progress as time passes', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
    vi.setSystemTime(NOW)
    serve({
      desktops: { desktops: [nextBookingOf('d1', '2026-06-15T08:30:00Z', '2026-06-15T09:30:00Z')] }
    })
    const wrapper = await mountView()
    expect(statusText(wrapper)).toContain('Next booking')

    vi.setSystemTime(new Date('2026-06-15T08:45:00Z'))
    vi.advanceTimersByTime(60_000)
    await nextTick()

    expect(statusText(wrapper)).toContain('Booking ends')
  })

  it('shows a placeholder until the item has loaded', async () => {
    serve({ desktopPriority: PENDING })
    const wrapper = await mountView()

    expect(wrapper.find('[data-slot="booking-loading"]').exists()).toBe(true)
    expect(wrapper.find('#statusbar').exists()).toBe(false)
    expect(wrapper.findComponent(Scheduler).exists()).toBe(false)
  })

  it.each([
    ['desktop', 'This desktop has no GPU profile'],
    ['deployment', 'This deployment has no GPU profile']
  ] as const)('says a %s without a GPU profile has nothing to book', async (type, message) => {
    serve({
      desktopBookings: noGpuProfile,
      desktopPriority: noGpuProfile,
      deploymentBookings: noGpuProfile,
      deploymentPriority: noGpuProfile
    })
    const wrapper = await mountView(type, 'x1')

    expect(wrapper.find('[data-slot="booking-no-gpu-profile"]').text()).toContain(message)
    expect(wrapper.findComponent(Scheduler).exists()).toBe(false)
    expect(wrapper.find('[data-slot="booking-load-error"]').exists()).toBe(false)
  })

  it('says why a deployment whose desktops differ cannot be booked', async () => {
    const differ = {
      error: 'precondition_required',
      description_code: 'deployment_reservables_not_equal'
    }
    serve({ deploymentBookings: differ, deploymentPriority: differ })
    const wrapper = await mountView('deployment', 'dep1')

    expect(wrapper.find('[data-slot="booking-load-error"]').text()).toContain(
      'different GPU profiles'
    )
  })

  it('reports a failed load and loads again on retry', async () => {
    serve({ desktopBookings: new TypeError('Failed to fetch') })
    const wrapper = await mountView()

    const error = wrapper.find('[data-slot="booking-load-error"]')
    expect(error.text()).toContain(i18n.global.t('api.loading-error'))
    expect(wrapper.findComponent(Scheduler).exists()).toBe(false)

    serve()
    await error.find('button').trigger('click')
    await flushPromises()
    await nextTick()
    expect(wrapper.find('[data-slot="booking-load-error"]').exists()).toBe(false)
    expect(eventTexts(wrapper, ':not([data-background])')).toHaveLength(1)
  })

  function present<T>(value: T | null | undefined, what: string): T {
    if (value == null) throw new Error(`missing ${what}`)
    return value
  }
  const dialog = () => document.querySelector<HTMLElement>('[role="dialog"]')
  const openDialog = () => present(dialog(), 'dialog')
  const field = (label: string) => {
    const element = present(
      Array.from(openDialog().querySelectorAll('label')).find((candidate) =>
        candidate.textContent?.trim().startsWith(label)
      ),
      `label ${label}`
    )
    return document.getElementById(element.htmlFor) as HTMLInputElement
  }
  const submitModal = async () => {
    present(openDialog().querySelector('form'), 'form').dispatchEvent(
      new Event('submit', { cancelable: true })
    )
    await flushPromises()
    await nextTick()
  }
  // The drags below go over Sunday, the last lane.
  const sunday = {
    start: new Date(2026, 5, 21, 6).toISOString(),
    end: new Date(2026, 5, 21, 23).toISOString(),
    event_type: 'available',
    units: 1
  }
  const serveSunday = (bookings: unknown[] = [booking]) =>
    serve({ desktopBookings: [...bookings, morning, noon, sunday] })
  const dragLane = async (wrapper: Wrapper) => {
    const lanes = wrapper.findAll('[data-slot="scheduler-week-lane"]')
    const lane = present(lanes[lanes.length - 1], 'lane')
    ;(lane.element as HTMLElement).getBoundingClientRect = () =>
      ({ top: 0, height: 240 }) as DOMRect
    await lane.trigger('pointerdown', { clientY: 100, pointerId: 1 })
    await lane.trigger('pointermove', { clientY: 140, pointerId: 1 })
    await lane.trigger('pointerup', { clientY: 140, pointerId: 1 })
    await flushPromises()
    const [payload] = present(
      wrapper.findComponent(Scheduler).emitted('dragCreate'),
      'drag'
    )[0] as [{ start: Date; end: Date }]
    return payload
  }

  it('opens the booking modal with the dragged range', async () => {
    serveSunday()
    const wrapper = await mountView()

    const { start, end } = await dragLane(wrapper)

    expect(dialog()).not.toBeNull()
    expect(field('Start date').value).toBe(formatAsDate(start))
    expect(field('Start time').value).toBe(formatAsTime(start))
    expect(field('End date').value).toBe(formatAsDate(end))
    expect(field('End time').value).toBe(formatAsTime(end))
  })

  const notice = () => openDialog().querySelector('[data-slot="booking-start-adjusted"]')

  it('opens the dragged range without a notice when it respects the advance time', async () => {
    serveSunday()
    const wrapper = await mountView()

    await dragLane(wrapper)

    expect(dialog()).not.toBeNull()
    expect(notice()).toBeNull()
  })

  it('tells why the start was moved when a drag begins inside the advance time', async () => {
    serveSunday()
    const wrapper = await mountView()
    const { start } = await dragLane(wrapper)
    present(
      Array.from(openDialog().querySelectorAll('button')).find(
        (b) => b.textContent?.trim() === 'Cancel'
      ),
      'cancel'
    ).click()
    await flushPromises()
    vi.setSystemTime(new Date(start.getTime() - 10 * 60_000))

    await dragLane(wrapper)

    expect(notice()?.getAttribute('role')).toBe('status')
    expect(notice()?.textContent?.trim()).toBe(
      `The start was moved to ${field('Start time').value} because the booking requires 30 minutes' notice.`
    )
    const moved = new Date(`${field('Start date').value}T${field('Start time').value}`)
    expect(moved.getTime()).toBeGreaterThan(Date.now() + 30 * 60_000)
  })

  it('refuses a drag over an existing booking of the item and says so', async () => {
    serveSunday()
    const first = await mountView()
    const { start, end } = await dragLane(first)
    first.unmount()
    document.body.replaceChildren()
    serveSunday([{ ...booking, start: start.toISOString(), end: end.toISOString() }])
    const wrapper = await mountView()

    await dragLane(wrapper)

    expect(dialog()).toBeNull()
    expect(toast.error).toHaveBeenCalledWith('There is already a booking at this time.')
  })

  it('opens the modal when the drag only touches the end of an existing booking', async () => {
    serveSunday()
    const first = await mountView()
    const { start, end } = await dragLane(first)
    first.unmount()
    document.body.replaceChildren()
    serveSunday([
      {
        ...booking,
        start: new Date(start.getTime() - 60 * 60_000).toISOString(),
        end: start.toISOString()
      }
    ])
    const wrapper = await mountView()

    await dragLane(wrapper)

    expect(dialog()).not.toBeNull()
    expect(toast.error).not.toHaveBeenCalled()
    expect(field('End time').value).toBe(formatAsTime(end))
  })

  describe.each([
    ['Week', 'scheduler-week-lane', 5],
    ['Day', 'scheduler-day-column', 0]
  ])('pointing at a time in the %s view', (name, slot, index) => {
    const saturday = (hour: number) => new Date(2026, 5, 20, hour).toISOString()
    const open = async (extra: unknown[] = []) => {
      serve({
        desktopBookings: [
          { ...sunday, start: saturday(10), end: saturday(14) },
          { ...booking, start: saturday(14), end: saturday(15) },
          ...extra
        ]
      })
      const wrapper = await mountView()
      if (name === 'Day') {
        await switchView(wrapper, 'Day')
        for (let day = new Date().getDate(); day < 20; day++) {
          await wrapper.find('[data-slot="scheduler-next-button"]').trigger('click')
        }
        await flushPromises()
      }
      const lane = wrapper.findAll(`[data-slot="${slot}"]`)[index]
      // 10px an hour from 00:00.
      ;(lane.element as HTMLElement).getBoundingClientRect = () =>
        ({ top: 0, height: 240 }) as DOMRect
      const at = (hour: number) => ({ clientX: 0, clientY: hour * 10, pointerId: 1 })
      const guide = () => wrapper.find('[data-slot="scheduler-time-guide"]')
      const press = async (hour: number) => {
        await lane.trigger('pointerdown', at(hour))
        await lane.trigger('pointerup', at(hour))
        await flushPromises()
      }
      return { wrapper, lane, at, guide, press }
    }

    it('shows the time everywhere, locked and without the pointer cursor where no booking can start', async () => {
      const { lane, at, guide } = await open()

      await lane.trigger('pointermove', at(11.5))
      expect(guide().text()).toMatch(/^11:30 AM\s*Add booking$/)
      expect(guide().attributes('data-locked')).toBeUndefined()
      expect(lane.classes()).toContain('cursor-pointer')

      for (const [hour, time] of [
        [8, '08:00 AM'],
        [14.5, '02:30 PM'],
        [17, '05:00 PM'],
        [24, '12:00 AM']
      ] as const) {
        await lane.trigger('pointermove', at(hour))
        expect(guide().text()).toBe(time)
        expect((guide().element as HTMLElement).style.top).toBe(`${(hour / 24) * 100}%`)
        expect(guide().attributes('data-locked')).toBe('true')
        expect(lane.classes()).not.toContain('cursor-pointer')
      }

      await lane.trigger('pointermove', at(11.5))
      await lane.trigger('pointerleave')
      expect(guide().exists()).toBe(false)
    })

    it('keeps the guide with the availability layer off, but not over a booking', async () => {
      const { wrapper, lane, at, guide } = await open()
      const toggle = wrapper.findAll('[aria-pressed]').find((b) => b.text() === 'Availability')
      await present(toggle, 'toggle').trigger('click')

      await lane.trigger('pointermove', at(11.5))
      expect(guide().attributes('data-locked')).toBeUndefined()

      await lane
        .find('[data-slot="scheduler-event"]:not([data-background])')
        .trigger('pointermove', at(14.5))
      expect(guide().exists()).toBe(false)
    })

    it('opens the modal at the time clicked, up to the end of the window', async () => {
      const { press } = await open()

      await press(13.5)

      expect(field('Start date').value).toBe('2026-06-20')
      expect(field('Start time').value).toBe('13:30')
      expect(field('End time').value).toBe('14:00')
    })

    it('takes a press that barely moves as a click', async () => {
      const { wrapper, lane, at } = await open()

      await lane.trigger('pointerdown', at(11))
      await lane.trigger('pointermove', at(11.2))
      await lane.trigger('pointerup', at(11.2))
      await flushPromises()

      expect(wrapper.findComponent(Scheduler).emitted('dragCreate')).toBeUndefined()
      expect(field('End time').value).toBe('12:00')
    })

    it('keeps the dragged range when the browser sends a click after it', async () => {
      const { wrapper, lane, at } = await open()

      await lane.trigger('pointerdown', at(11))
      await lane.trigger('pointermove', at(13))
      await lane.trigger('pointerup', at(13))
      await lane.find('[aria-hidden="true"]').trigger('click')
      await flushPromises()

      expect(wrapper.findComponent(Scheduler).emitted('cellClick')).toBeUndefined()
      expect(field('End time').value).toBe('13:00')
    })

    it.each([
      ['in the past', 11, 'This time has already passed.'],
      ['without the notice required', 12.25, 'Book at least 30 min in advance.'],
      ['when fully booked', 15.5, 'All the places are taken at this time.'],
      ['without a plan', 17, 'There is no availability at this time.']
    ])('says why on a click %s', async (_, hour, message) => {
      const { lane, at } = await open([
        { ...sunday, start: saturday(15), end: saturday(16), event_type: 'unavailable' }
      ])
      vi.setSystemTime(new Date(2026, 5, 20, 12))

      const target = lane.find(
        `[data-slot="${slot === 'scheduler-day-column' ? 'scheduler-day-cell' : 'scheduler-week-cell'}"]`
      )
      await target.trigger('pointerdown', at(hour))
      await target.trigger('pointerup', at(hour))
      await target.trigger('click')
      await flushPromises()

      expect(dialog()).toBeNull()
      expect(toast.warning).toHaveBeenCalledOnce()
      expect(toast.warning).toHaveBeenCalledWith(message, { id: 'booking-locked' })
    })

    it('stripes the window up to the first time that can be booked', async () => {
      // 11:00 plus the 30 minutes' notice: the next quarter after 11:30.
      vi.setSystemTime(new Date(2026, 5, 20, 11))
      const { lane, at, guide } = await open([
        { ...sunday, start: saturday(7), end: saturday(9) },
        { ...sunday, start: saturday(16), end: saturday(18) },
        { ...sunday, start: saturday(18), end: saturday(19), event_type: 'unavailable' }
      ])
      const fades = lane
        .findAll('[data-slot="scheduler-event"][data-background]')
        .filter((card) => card.text().includes('Available'))
        .map((card) => {
          const fade = card.find('[data-slot="scheduler-event-fade"]')
          return [
            fade.exists() && (fade.element as HTMLElement).style.height,
            card.find('[data-slot="scheduler-event-text"]').classes().includes('w-fit'),
            card.classes().includes('border-success-300')
          ]
        })
      expect(fades).toEqual([
        ['100%', true, true],
        ['43.75%', true, false],
        [false, false, false]
      ])
      expect(lane.findAll('[data-slot="scheduler-event-fade"]')).toHaveLength(2)

      await lane.trigger('pointermove', at(11.5))
      expect(guide().attributes('data-locked')).toBe('true')
      expect(lane.classes()).toContain('cursor-not-allowed')
      await lane.trigger('pointermove', at(11.75))
      expect(guide().attributes('data-locked')).toBeUndefined()
    })

    it('starts nothing outside the availability, even with its layer hidden', async () => {
      const { wrapper, lane, at, press } = await open()
      const toggle = wrapper.findAll('[aria-pressed]').find((b) => b.text() === 'Availability')
      await present(toggle, 'toggle').trigger('click')

      await press(17)
      await lane.trigger('pointerdown', at(17))
      await lane.trigger('pointermove', at(19))
      await lane.trigger('pointerup', at(19))
      await lane.trigger('pointerdown', { ...at(11), button: 2 })
      await lane.trigger('pointerup', { ...at(11), button: 2 })
      await flushPromises()

      expect(wrapper.findComponent(Scheduler).emitted('dragCreate')).toBeUndefined()
      expect(dialog()).toBeNull()
    })
  })

  it('opens the booking modal from the add booking button, starting in the future', async () => {
    const wrapper = await mountView()

    const add = present(
      wrapper.findAll('[data-slot="scheduler"] button').find((b) => b.text() === 'Add booking'),
      'add booking'
    )
    await add.trigger('click')
    await flushPromises()

    const start = new Date(`${field('Start date').value}T${field('Start time').value}`)
    const end = new Date(`${field('End date').value}T${field('End time').value}`)
    expect(start.getTime()).toBeGreaterThan(NOW.getTime())
    expect(end.getTime() - start.getTime()).toBe(60 * 60_000)
  })

  it.each(['d1', 'd2', 'd5'])(
    'shows the bookings toggle of %s in the colour of its cards, only while it is on',
    async (id) => {
      const wrapper = await mountView('desktop', id)
      const toggle = () =>
        present(
          wrapper.findAll('button[aria-pressed]').find((b) => b.text() === 'Bookings'),
          'bookings toggle'
        )
      const background = present(
        wrapper
          .find('[data-slot="scheduler-event"]:not([data-background])')
          .classes()
          .find((name) => /^bg-booking-\d-bg$/.test(name)),
        'colour of the card'
      )
      expect(toggle().attributes('aria-pressed')).toBe('true')
      expect(toggle().classes()).toContain(background)

      await toggle().trigger('click')
      expect(toggle().attributes('aria-pressed')).toBe('false')
      expect(toggle().classes()).not.toContain(background)
    }
  )

  describe('clicking a day of the month', () => {
    // The month of June 2026 starts on a Monday, so its first cell is the 1st.
    const clickDay = async (wrapper: Wrapper, date: number) => {
      await switchView(wrapper, 'Month')
      const cells = wrapper.findAll('[data-slot="scheduler-month-day"]')
      await present(cells[date - 1], 'day').trigger('click')
      await flushPromises()
    }
    const draftRange = () =>
      ['Start', 'End'].map(
        (edge) => `${field(`${edge} date`).value} ${field(`${edge} time`).value}`
      )

    const iso = (date: number, hour: number) => new Date(2026, 5, date, hour).toISOString()
    const windowOf = (event_type: string, date: number, from: number, to: number) => ({
      start: iso(date, from),
      end: iso(date, to),
      event_type,
      units: 1
    })
    const marks = (wrapper: Wrapper) =>
      wrapper
        .findAll('[data-slot="scheduler-month-day-number"]')
        .map((number) => number.text().split(', ')[1])

    it.each([
      ['at 09:00 when the plan allows it', 0, 24, '09:00', '10:00'],
      ['with the plan when it begins later', 16, 20, '16:00', '17:00']
    ])('opens the booking modal on that day %s', async (_, from, to, start, end) => {
      serve({ desktopBookings: [windowOf('available', 18, from, to)] })
      const wrapper = await mountView()
      await clickDay(wrapper, 18)

      expect(draftRange()).toEqual([`2026-06-18 ${start}`, `2026-06-18 ${end}`])
    })

    it('respects the advance time today', async () => {
      vi.setSystemTime(new Date(2026, 5, 15, 12, 0))
      serve({ desktopBookings: [windowOf('available', 15, 8, 20)] })
      const wrapper = await mountView()
      await clickDay(wrapper, 15)

      expect(draftRange()).toEqual(['2026-06-15 12:45', '2026-06-15 13:45'])
    })

    it('marks only the days that can be booked, without cards for the windows', async () => {
      serve({
        desktopBookings: [
          windowOf('available', 17, 9, 12),
          windowOf('overridable', 18, 9, 12),
          windowOf('unavailable', 19, 9, 12)
        ]
      })
      const wrapper = await mountView()
      await switchView(wrapper, 'Month')

      expect(marks(wrapper).slice(13, 20)).toEqual([
        undefined,
        undefined,
        undefined,
        'Available',
        'Available',
        undefined,
        undefined
      ])
      expect(wrapper.findAll('[data-slot="scheduler-month-day"].bg-success-50')).toHaveLength(2)
      expect(eventTexts(wrapper)).toEqual([])
    })

    it('does nothing on a past, full or unplanned day', async () => {
      serve({
        desktopBookings: [windowOf('available', 14, 9, 12), windowOf('unavailable', 19, 9, 12)]
      })
      const wrapper = await mountView()
      for (const date of [14, 19, 20]) {
        await clickDay(wrapper, date)
        expect(dialog(), String(date)).toBeNull()
      }
    })

    it('hides the marks with the availability layer, but not which days can be booked', async () => {
      serve({ desktopBookings: [windowOf('available', 18, 9, 12)] })
      const wrapper = await mountView()
      await switchView(wrapper, 'Month')
      await switchView(wrapper, 'Availability')
      expect(wrapper.find('[data-slot="scheduler-month-day"].bg-success-50').exists()).toBe(false)
      expect(marks(wrapper).filter(Boolean)).toEqual([])
      const icons = wrapper.findAll('[data-slot="scheduler-month-day-action"]')
      expect(icons.map((icon) => icon.classes().includes('bg-gray-warm-600'))).toEqual([true])

      await clickDay(wrapper, 20)
      expect(dialog()).toBeNull()
      await clickDay(wrapper, 18)
      expect(dialog()).not.toBeNull()
    })

    it('opens only the booking when the click is on its card', async () => {
      const wrapper = await mountView()
      await switchView(wrapper, 'Month')
      await wrapper.find('[data-slot="scheduler-event"]').trigger('click')
      await flushPromises()

      expect(document.querySelectorAll('[role="dialog"]')).toHaveLength(1)
      expect(field('Title').value).toBe(booking.title)
    })
  })

  it('creates the booking, closes the modal and reloads the calendar', async () => {
    serveSunday()
    const wrapper = await mountView()
    const { start, end } = await dragLane(wrapper)
    const loadsBefore = api.calls.filter((url) => url === URL.desktopBookings).length

    await submitModal()

    expect(api.posts).toEqual([
      {
        url: '/api/v4/item/booking/event',
        body: {
          item_id: 'd1',
          item_type: 'desktop',
          title: null,
          start: start.toISOString(),
          end: end.toISOString()
        }
      }
    ])
    expect(dialog()).toBeNull()
    expect(api.calls.filter((url) => url === URL.desktopBookings).length).toBeGreaterThan(
      loadsBefore
    )
  })

  it("keeps the modal open with the API's reason when the booking is refused", async () => {
    serveSunday()
    api.postResult = { error: 'conflict', description_code: 'booking_does_not_fit_date' }
    const wrapper = await mountView()
    await dragLane(wrapper)

    await submitModal()

    expect(dialog()).not.toBeNull()
    expect(openDialog().querySelector('[data-slot="booking-api-error"]')?.textContent?.trim()).toBe(
      'The booking does not fit in requested date'
    )
  })

  const clickBooking = async (wrapper: Wrapper) => {
    await wrapper.find('[data-slot="scheduler-event"]:not([data-background])').trigger('click')
    await flushPromises()
  }
  const press = async (text: string) => {
    present(
      Array.from(openDialog().querySelectorAll('button')).find(
        (b) => b.textContent?.trim() === text
      ),
      `button ${text}`
    ).click()
    await flushPromises()
    await nextTick()
  }

  describe('changing a booking', () => {
    const MINUTE = 60_000
    const at = (value: string, minutes = 0) => new Date(parse(value).getTime() + minutes * MINUTE)
    const theirs = {
      ...booking,
      id: 'bk2',
      title: 'Exam',
      start: '2026-06-16T14:00+0000',
      end: '2026-06-16T15:00+0000',
      user_id: 'someone-else'
    }
    const started = {
      ...booking,
      id: 'bk3',
      title: 'Running',
      start: '2026-06-15T07:00+0000',
      end: '2026-06-15T09:00+0000'
    }

    const card = (wrapper: Wrapper, title: string) =>
      present(
        wrapper
          .findAll('[data-slot="scheduler-event"]:not([data-background])')
          .find((candidate) => candidate.attributes('aria-label')?.startsWith(`${title},`)),
        `card ${title}`
      )
    const edges = (wrapper: Wrapper, title: string) =>
      card(wrapper, title)
        .findAll('[data-edge]')
        .map((edge) => edge.attributes('data-edge'))
    const pointer = (type: string, clientX: number, clientY: number) => {
      const event = new MouseEvent(type, { bubbles: true, clientX, clientY, button: 0 })
      Object.defineProperty(event, 'pointerId', { value: 1 })
      return event
    }
    // A lane is the whole day, a pixel each minute, and a day column is 100 pixels wide.
    const drag = async (
      wrapper: Wrapper,
      title: string,
      { dx = 0, dy = 0, edge }: { dx?: number; dy?: number; edge?: 'start' | 'end' }
    ) => {
      const element = card(wrapper, title).element
      const rect = { top: 0, left: 0, height: 24 * 60, width: 100 } as DOMRect
      for (const slot of ['scheduler-week-lane', 'scheduler-week-day']) {
        const box = present(element.closest<HTMLElement>(`[data-slot="${slot}"]`), slot)
        box.getBoundingClientRect = () => rect
      }
      const target = edge
        ? present(element.querySelector(`[data-edge="${edge}"]`), `${edge} edge`)
        : element
      target.dispatchEvent(pointer('pointerdown', 0, 0))
      window.dispatchEvent(pointer('pointermove', dx, dy))
      await nextTick()
      window.dispatchEvent(pointer('pointerup', dx, dy))
      await flushPromises()
      await nextTick()
    }
    const type = async (label: string, value: string) => {
      const input = field(label)
      input.value = value
      input.dispatchEvent(new Event('input'))
      input.dispatchEvent(new Event('blur'))
      await flushPromises()
    }
    const formatDate = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short' })
      .format
    const stepText = () =>
      document.getElementById(present(openDialog().getAttribute('aria-describedby'), 'description'))
        ?.textContent
    const dialogTitle = () =>
      document
        .getElementById(present(openDialog().getAttribute('aria-labelledby'), 'title'))
        ?.textContent?.trim()
    const update = (start: Date, end: Date, title = booking.title) => ({
      url: '/api/v4/item/booking/event/{booking_id}/edit',
      path: { booking_id: 'bk1' },
      body: { title, start: start.toISOString(), end: end.toISOString() }
    })

    it('lets the user move and stretch only the upcoming bookings they may change', async () => {
      serve({ desktopBookings: [booking, theirs, started, morning, noon] })
      const wrapper = await mountView()

      expect(edges(wrapper, 'Lab session')).toEqual(['start', 'end'])
      expect(card(wrapper, 'Lab session').classes()).toContain('cursor-grab')
      expect(edges(wrapper, 'Exam')).toEqual([])
      expect(card(wrapper, 'Exam').classes()).not.toContain('cursor-grab')
      expect(edges(wrapper, 'Running')).toEqual([])

      await drag(wrapper, 'Running', { dy: 60 })

      expect(dialog()).toBeNull()
    })

    it('asks before moving a dropped booking, and shows it where it was dropped', async () => {
      const wrapper = await mountView()

      await drag(wrapper, 'Lab session', { dy: 60 })

      const start = at(booking.start, 60)
      const end = at(booking.end, 60)
      expect(dialogTitle()).toBe('Change this booking?')
      expect(stepText()).toContain(
        `The booking will run from ${formatDate(start)} to ${formatDate(end)}.`
      )
      expect(eventTexts(wrapper, ':not([data-background])')).toEqual([
        `Lab session ${localRange(start.toISOString(), end.toISOString())}`
      ])
      expect(api.puts).toEqual([])
    })

    it('moves the booking once the change is confirmed', async () => {
      const wrapper = await mountView()
      await drag(wrapper, 'Lab session', { dy: 60 })

      await press('Change booking')

      expect(api.puts).toEqual([update(at(booking.start, 60), at(booking.end, 60))])
      expect(dialog()).toBeNull()
      expect(toast.success).toHaveBeenCalledWith('Booking updated')
    })

    it('goes back to the form with the dropped dates, and puts the booking back on cancel', async () => {
      const wrapper = await mountView()
      await drag(wrapper, 'Lab session', { dy: 60 })

      await press('Back')

      const start = at(booking.start, 60)
      expect(field('Start date').value).toBe(formatAsDate(start))
      expect(field('Start time').value).toBe(formatAsTime(start))
      expect(field('End time').value).toBe(formatAsTime(at(booking.end, 60)))
      expect(eventTexts(wrapper, ':not([data-background])')).toEqual([
        `Lab session ${localRange(booking.start, booking.end)}`
      ])

      await press('Cancel')

      expect(dialog()).toBeNull()
      expect(api.puts).toEqual([])
    })

    it('stretches the end and the start of a booking', async () => {
      const wrapper = await mountView()

      await drag(wrapper, 'Lab session', { dy: 30, edge: 'end' })
      await press('Change booking')
      await drag(wrapper, 'Lab session', { dy: -30, edge: 'start' })
      await press('Change booking')

      expect(api.puts).toEqual([
        update(at(booking.start), at(booking.end, 30)),
        update(at(booking.start, -30), at(booking.end))
      ])
    })

    it("stretches a booking's end into the next day", async () => {
      serve({ desktopPriority: { ...priority, max_time: 2000 } })
      const wrapper = await mountView()

      await drag(wrapper, 'Lab session', { dx: 100, edge: 'end' })

      const end = at(booking.end, 24 * 60)
      expect(stepText()).toContain(
        `The booking will run from ${formatDate(at(booking.start))} to ${formatDate(end)}.`
      )
      await press('Change booking')
      expect(api.puts).toEqual([update(at(booking.start), end)])
    })

    it('moves a booking to another day, and warns when the new time may displace others', async () => {
      const wrapper = await mountView()

      await drag(wrapper, 'Lab session', { dx: 100 })

      expect(
        openDialog().querySelector('[data-slot="booking-confirm-alert"]')?.textContent?.trim()
      ).toBe(
        'This time includes bookings with a lower priority. If you continue, they may be affected.'
      )
      await press('Change booking')
      expect(api.puts).toEqual([update(at(booking.start, 24 * 60), at(booking.end, 24 * 60))])
    })

    // NOW is 08:00 and the rule needs 30 minutes' notice: the first start offered is 08:45.
    const firstAllowed = new Date('2026-06-15T08:45:00Z')
    const noticeText = () =>
      openDialog().querySelector('[data-slot="booking-start-adjusted"]')?.textContent?.trim()

    it('moves a booking dropped inside the advance time to the first start allowed, and says why', async () => {
      const wrapper = await mountView()

      await drag(wrapper, 'Lab session', { dy: -100 })

      const end = new Date(firstAllowed.getTime() + 60 * MINUTE)
      expect(toast.warning).not.toHaveBeenCalled()
      expect(stepText()).toContain(
        `The booking will run from ${formatDate(firstAllowed)} to ${formatDate(end)}.`
      )
      expect(noticeText()).toBe(
        `The start was moved to ${formatAsTime(firstAllowed)} because the booking requires 30 minutes' notice.`
      )
      await press('Change booking')
      expect(api.puts).toEqual([update(firstAllowed, end)])
    })

    it('cuts a start stretched into the advance time to the first start allowed', async () => {
      const start = '2026-06-15T09:00+0000'
      const end = '2026-06-15T10:00+0000'
      serve({ desktopBookings: [{ ...booking, start, end }, morning, noon] })
      const wrapper = await mountView()

      await drag(wrapper, 'Lab session', { dy: -60, edge: 'start' })

      expect(noticeText()).toContain(formatAsTime(firstAllowed))
      await press('Change booking')
      expect(api.puts).toEqual([update(firstAllowed, parse(end))])
    })

    it('still refuses a start inside the advance time typed in the form', async () => {
      const wrapper = await mountView()
      await clickBooking(wrapper)
      const soon = new Date('2026-06-15T08:20:00Z')

      await type('Start date', formatAsDate(soon))
      await type('Start time', formatAsTime(soon))
      await submitModal()

      expect(
        openDialog().querySelector('[data-slot="booking-api-error"]')?.textContent?.trim()
      ).toBe("A booking needs 30 minutes' notice.")
      expect(api.puts).toEqual([])
    })

    it('refuses a booking longer than the rule allows, and says why', async () => {
      const wrapper = await mountView()

      await drag(wrapper, 'Lab session', { dy: 90, edge: 'end' })

      expect(toast.warning).toHaveBeenCalledWith('A booking can last at most 120 minutes.')
      expect(dialog()).toBeNull()
      expect(api.puts).toEqual([])
    })

    it('refuses a drop onto another booking of the item, and says so', async () => {
      serve({
        desktopBookings: [
          booking,
          { ...theirs, start: '2026-06-15T12:00+0000', end: '2026-06-15T13:00+0000' },
          morning,
          noon
        ]
      })
      const wrapper = await mountView()

      await drag(wrapper, 'Lab session', { dy: 90 })

      expect(toast.warning).toHaveBeenCalledWith('There is already a booking at this time.')
      expect(dialog()).toBeNull()
      expect(api.puts).toEqual([])
    })

    it("keeps the step open with the API's reason when the change is refused", async () => {
      api.putResult = { error: 'conflict', description_code: 'booking_does_not_fit_date' }
      const wrapper = await mountView()
      await drag(wrapper, 'Lab session', { dy: 60 })

      await press('Change booking')

      expect(dialogTitle()).toBe('Change this booking?')
      expect(
        openDialog().querySelector('[data-slot="booking-api-error"]')?.textContent?.trim()
      ).toBe('The booking does not fit in requested date')
      const retry = Array.from(openDialog().querySelectorAll('button')).find(
        (b) => b.textContent?.trim() === 'Change booking'
      )
      expect(retry?.disabled).toBe(true)
    })

    it('refuses a drop onto a time fully booked by others, and says so', async () => {
      serve({
        desktopBookings: [
          booking,
          morning,
          { ...noon, end: '2026-06-15T12:00+0000' },
          {
            start: '2026-06-15T12:00+0000',
            end: '2026-06-15T13:00+0000',
            event_type: 'unavailable',
            units: -1
          },
          { ...noon, start: '2026-06-15T13:00+0000' }
        ]
      })
      const wrapper = await mountView()

      await drag(wrapper, 'Lab session', { dy: 90 })

      expect(toast.warning).toHaveBeenCalledWith('That time is fully booked.')
      expect(dialog()).toBeNull()
      expect(api.puts).toEqual([])
    })

    it('changes the dates typed in the form after asking', async () => {
      const wrapper = await mountView()
      await clickBooking(wrapper)
      const end = at(booking.end, 30)

      await type('End time', formatAsTime(end))
      await submitModal()
      await press('Change booking')

      expect(api.puts).toEqual([update(at(booking.start), end)])
    })

    it('saves a new title straight away', async () => {
      const wrapper = await mountView()
      await clickBooking(wrapper)

      await type('Title', 'Exam')
      await submitModal()

      expect(api.puts).toEqual([update(at(booking.start), at(booking.end), 'Exam')])
      expect(dialog()).toBeNull()
    })
  })

  describe('deleting a booking', () => {
    const buttonTexts = () =>
      Array.from(openDialog().querySelectorAll('button'))
        .map((b) => b.textContent?.trim())
        .filter(Boolean)

    it('opens the fields of an upcoming booking, ready to change', async () => {
      const wrapper = await mountView()

      await clickBooking(wrapper)

      const start = parse(booking.start)
      const end = parse(booking.end)
      expect(field('Title').value).toBe(booking.title)
      expect(field('Start date').value).toBe(formatAsDate(start))
      expect(field('Start time').value).toBe(formatAsTime(start))
      expect(field('End date').value).toBe(formatAsDate(end))
      expect(field('End time').value).toBe(formatAsTime(end))
      expect(field('Start date').readOnly).toBe(false)
      expect(buttonTexts()).toEqual(['Delete', 'Cancel', 'Save'])
    })

    it('opens a booking that has started read only', async () => {
      serve({
        desktopBookings: [
          { ...booking, start: '2026-06-15T07:00+0000', end: '2026-06-15T09:00+0000' },
          morning,
          noon
        ]
      })
      const wrapper = await mountView()

      await clickBooking(wrapper)

      expect(field('Start date').readOnly).toBe(true)
      expect(openDialog().querySelector('[data-slot="booking-locked"]')).not.toBeNull()
      expect(buttonTexts()).toEqual(['Cancel', 'Delete'])
    })

    const editIcons = (wrapper: Wrapper) =>
      wrapper.findAll('[data-slot="scheduler-event-hover-icon"]')

    it.each(['Day', 'Week', 'Month'])(
      'hints in the %s view that the booking can be edited, not the plan windows',
      async (name) => {
        const wrapper = await mountView()
        await switchView(wrapper, name)

        expect(editIcons(wrapper)).toHaveLength(1)
        expect(
          wrapper
            .find('[data-slot="scheduler-event"]:not([data-background])')
            .find('[data-slot="scheduler-event-hover-icon"]')
            .exists()
        ).toBe(true)
      }
    )

    it('gives no edit hint on a booking of another user', async () => {
      serve({ desktopBookings: [{ ...booking, user_id: 'someone-else' }, morning, noon] })
      const wrapper = await mountView()

      expect(eventTexts(wrapper, ':not([data-background])')).toHaveLength(1)
      expect(editIcons(wrapper)).toHaveLength(0)
    })

    it('gives no edit hint on a booking that has started', async () => {
      serve({
        desktopBookings: [
          { ...booking, start: '2026-06-15T07:00+0000', end: '2026-06-15T09:00+0000' },
          morning,
          noon
        ]
      })
      const wrapper = await mountView()

      expect(eventTexts(wrapper, ':not([data-background])')).toHaveLength(1)
      expect(editIcons(wrapper)).toHaveLength(0)
    })

    const bookingMenu = async (wrapper: Wrapper) => {
      await wrapper
        .find('[data-slot="scheduler-event"]:not([data-background])')
        .trigger('contextmenu')
      await flushPromises()
      return Array.from(document.querySelectorAll<HTMLElement>('[role="menuitem"]')).map(
        (item) => item
      )
    }

    it.each([
      ['an upcoming booking', booking],
      [
        'a booking that has started',
        { ...booking, start: '2026-06-15T07:00+0000', end: '2026-06-15T09:00+0000' }
      ]
    ])('copies the id of %s from its context menu', async (_, served) => {
      const writeText = vi.fn().mockResolvedValue(undefined)
      vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } })
      serve({ desktopBookings: [served, morning, noon] })
      const wrapper = await mountView()

      const items = await bookingMenu(wrapper)
      expect(items.map((item) => item.textContent?.trim())).toEqual(['Copy booking ID'])
      items[0].click()
      await flushPromises()

      expect(writeText).toHaveBeenCalledWith('bk1')
      vi.unstubAllGlobals()
    })

    it('offers no context menu on a booking of another user', async () => {
      serve({ desktopBookings: [{ ...booking, user_id: 'someone-else' }, morning, noon] })
      const wrapper = await mountView()

      expect(await bookingMenu(wrapper)).toHaveLength(0)
    })

    it('shows the id of the booking in its details on Ctrl+Alt+I', async () => {
      const wrapper = await mountView()
      await clickBooking(wrapper)
      expect(openDialog().querySelector('[data-slot="booking-id"]')).toBeNull()

      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'i', ctrlKey: true, altKey: true }))
      await flushPromises()

      expect(openDialog().querySelector('[data-slot="booking-id"]')?.textContent).toContain('bk1')
    })

    it('deletes the booking, closes the modal and reloads the calendar', async () => {
      const wrapper = await mountView()
      await clickBooking(wrapper)
      const loadsBefore = api.calls.filter((url) => url === URL.desktopBookings).length

      await press('Delete')

      expect(api.deletes).toEqual([
        { url: '/api/v4/item/booking/event/{booking_id}', path: { booking_id: 'bk1' } }
      ])
      expect(dialog()).toBeNull()
      expect(api.calls.filter((url) => url === URL.desktopBookings).length).toBeGreaterThan(
        loadsBefore
      )
    })

    it('closes on cancel without deleting', async () => {
      const wrapper = await mountView()
      await clickBooking(wrapper)

      await press('Cancel')

      expect(dialog()).toBeNull()
      expect(api.deletes).toEqual([])
    })

    it("keeps the modal open with the API's reason when the delete is refused", async () => {
      api.deleteResult = { error: 'forbidden', description_code: 'booking_does_not_fit_date' }
      const wrapper = await mountView()
      await clickBooking(wrapper)

      await press('Delete')

      expect(dialog()).not.toBeNull()
      expect(
        openDialog().querySelector('[data-slot="booking-api-error"]')?.textContent?.trim()
      ).toBe('The booking does not fit in requested date')
    })

    it('does not open the modal for a booking of another user', async () => {
      serve({ desktopBookings: [{ ...booking, user_id: 'someone-else' }, morning, noon] })
      const wrapper = await mountView()

      await clickBooking(wrapper)

      expect(dialog()).toBeNull()
    })

    it('opens the modal for a booking of another user in a deployment', async () => {
      serve({
        deployments: {
          deployments: [nextBookingOf('dep1', '2026-06-16T10:00:00Z', '2026-06-16T12:00:00Z')]
        },
        deploymentBookings: [{ ...booking, item_id: 'dep1', user_id: 'someone-else' }, morning]
      })
      const wrapper = await mountView('deployment', 'dep1')

      await clickBooking(wrapper)

      expect(dialog()).not.toBeNull()
    })

    it('opens the modal for a booking of another user when the user is an admin or a manager', async () => {
      serve({ desktopBookings: [{ ...booking, user_id: 'someone-else' }, morning, noon] })
      for (const role_id of ['admin', 'manager']) {
        me.user = { user_id: 'me', role_id }
        const wrapper = await mountView()

        await clickBooking(wrapper)

        expect(dialog(), role_id).not.toBeNull()
        wrapper.unmount()
        document.body.replaceChildren()
      }
    })

    it('deletes a booking that has already started', async () => {
      serve({
        desktopBookings: [
          { ...booking, start: '2026-06-15T07:00+0000', end: '2026-06-15T09:00+0000' },
          morning,
          noon
        ]
      })
      const wrapper = await mountView()
      await clickBooking(wrapper)

      await press('Delete')

      expect(api.deletes).toHaveLength(1)
      expect(dialog()).toBeNull()
    })
  })
})

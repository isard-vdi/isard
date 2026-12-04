import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { nextTick, reactive } from 'vue'

import { Scheduler, computeRange, toDate, type SchedulerEvent } from '@/components/scheduler'
import { i18n } from '@/lib/i18n'

const PENDING = vi.hoisted(() => Symbol('pending'))
const route = vi.hoisted(() => ({ params: { type: 'desktop', id: 'd1' } }))
const api = vi.hoisted(() => ({
  responses: {} as Record<string, unknown>,
  calls: [] as string[]
}))

vi.mock('vue-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRoute: () => route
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
    getConfig: () => ({ baseUrl: 'http://test' })
  }
}))

import BookingView from './BookingView.vue'

enableAutoUnmount(afterEach)

const URL = {
  desktopBookings: '/api/v4/item/booking/get-desktop/{item_id}',
  deploymentBookings: '/api/v4/item/booking/get-deployment/{item_id}',
  desktopPriority: '/api/v4/items/bookings/get-priority-desktop/{item_id}',
  deploymentPriority: '/api/v4/items/bookings/get-priority-deployment/{item_id}',
  desktops: '/api/v4/items/desktops',
  deployments: '/api/v4/items/deployments'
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
  editable: true,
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
    global: { plugins: [i18n, [VueQueryPlugin, { queryClient }]] },
    attachTo: document.body
  })
  await flushPromises()
  await nextTick()
  return wrapper
}

type Wrapper = Awaited<ReturnType<typeof mountView>>

const eventTexts = (wrapper: Wrapper, selector = '') =>
  wrapper.findAll(`[data-slot="scheduler-event"]${selector}`).map((event) =>
    Array.from(event.element.children)
      .map((part) => part.textContent?.trim())
      .join(' ')
  )

const statusText = (wrapper: Wrapper) => wrapper.find('[data-slot="booking-status-next"]').text()

describe('BookingView', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(NOW)
    i18n.global.locale.value = 'en-US'
    api.calls = []
    serve()
  })

  afterEach(() => {
    vi.useRealTimers()
    document.body.replaceChildren()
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

  it('says nothing can be booked on dates without a window, and still shows the calendar', async () => {
    serve({ desktopBookings: [booking] })
    const wrapper = await mountView()

    expect(wrapper.find('[data-slot="booking-nothing-bookable"]').text()).toBe(
      'Nothing can be booked on these dates.'
    )
    expect(eventTexts(wrapper, '[data-variant="destructive"]')).toHaveLength(7)
    expect(eventTexts(wrapper, ':not([data-background])')).toHaveLength(1)
  })

  it('says everything is booked when the plan is full on the dates shown', async () => {
    const full = { ...morning, event_type: 'unavailable', units: 0 }
    serve({ desktopBookings: [booking, full] })
    const wrapper = await mountView()

    expect(wrapper.find('[data-slot="booking-nothing-bookable"]').text()).toBe(
      'Everything is booked on these dates.'
    )
    expect(eventTexts(wrapper, '[data-variant="destructive"]')).toContain(
      `Fully booked ${localRange(full.start, full.end)}`
    )
  })

  it('says nothing can be booked when the only windows lie outside the dates shown', async () => {
    const farAway = { ...morning, start: '2400-12-22T20:00:00Z', end: '2400-12-22T21:00:00Z' }
    serve({ desktopBookings: [booking, farAway] })
    const wrapper = await mountView()

    expect(wrapper.find('[data-slot="booking-nothing-bookable"]').exists()).toBe(true)
  })

  it("shows the item's booking limits", async () => {
    const wrapper = await mountView()

    const limits = wrapper.find('[data-slot="booking-status-limits"]').text()
    expect(limits).toContain('30 min')
    expect(limits).toContain('120 min')
    expect(limits).toMatch(/Maximum bookings:\s*2/)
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

  it('creates nothing when the grid is dragged', async () => {
    const wrapper = await mountView()
    const lane = wrapper.find('[data-slot="scheduler-week-lane"]')
    ;(lane.element as HTMLElement).getBoundingClientRect = () =>
      ({ top: 0, height: 240 }) as DOMRect

    await lane.trigger('pointerdown', { clientY: 100, pointerId: 1 })
    await lane.trigger('pointermove', { clientY: 140, pointerId: 1 })
    await lane.trigger('pointerup', { clientY: 140, pointerId: 1 })

    const scheduler = wrapper.findComponent(Scheduler)
    expect(scheduler.emitted('dragCreate')).toBeUndefined()
    expect(scheduler.emitted('cellClick')).toBeUndefined()
  })
})

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'

// Shared with the mocked client.gen factory, which is hoisted above the imports.
const routerPush = vi.hoisted(() => vi.fn())
const notificationsResponse = vi.hoisted(() => ({ status: 200, body: {} as unknown }))

// The real generated apiv4 client, wired to the SAME navigation decision
// src/main.ts registers. main.ts itself cannot be imported here (it boots the
// whole app), so the shared function is what keeps this honest: reverting the
// fix in lib/api-response-navigation.ts must fail this test.
vi.mock('@/gen/oas/apiv4/client.gen', async () => {
  const { createClient, createConfig } =
    await vi.importActual<typeof import('@/gen/oas/apiv4/client')>('@/gen/oas/apiv4/client')
  const { handleApiResponseNavigation } = await vi.importActual<
    typeof import('@/lib/api-response-navigation')
  >('@/lib/api-response-navigation')
  // Absolute baseUrl: node's Request cannot parse a bare path the way a browser can.
  const client = createClient(createConfig({ baseUrl: 'http://apiv4.test' }))
  client.interceptors.response.use(async (response, _request, options) => {
    const { meta } = options as typeof options & { meta?: Record<string, unknown> }
    handleApiResponseNavigation(response.status, meta, {
      logout: () => routerPush({ name: 'login' }),
      navigate: (to) => routerPush(to)
    })
    return response
  })
  return { client }
})

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: {}, name: 'desktops' }),
  useRouter: () => ({ push: routerPush }),
  RouterLink: { template: '<a><slot /></a>' }
}))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (k: string) => k,
    d: () => 'D'
  }),
  // @/lib/i18n.ts (pulled in transitively) calls createI18n at module load.
  createI18n: () => ({ global: { locale: { value: 'en-US' }, t: (k: string) => k } })
}))

vi.mock('@vueuse/integrations/useCookies', () => ({
  useCookies: () => ({ get: vi.fn(), set: vi.fn() })
}))

// The desktop-card barrel transitively pulls NoVNC.vue → @novnc/novnc, which
// has no resolvable entry under vitest. DesktopCard re-emits desktop-start.
vi.mock('@/components/desktop-card', () => ({
  DesktopCard: {
    name: 'DesktopCard',
    props: ['desktop'],
    emits: ['desktopStart'],
    template:
      '<button data-test="desktop-start" @click="$emit(\'desktopStart\')">{{ desktop.name }}</button>'
  },
  DesktopCardSkeleton: { template: '<div data-test="desktop-card-skeleton" />' },
  DesktopCardNetworksOverlay: { template: '<div />' }
}))
vi.mock('@/components/desktop-card/desktop-storage-modal', () => ({
  DesktopStorageModal: { template: '<div data-test="storage-modal" />' }
}))
vi.mock('@/components/desktops-data-table', () => ({
  DesktopsDataTable: { template: '<div data-test="desktops-table" />' }
}))
vi.mock('@/components/desktops', () => ({
  DomainInfoModal: { template: '<div />' },
  DirectViewerModal: { template: '<div />' },
  DesktopBastionInfoModal: { template: '<div />' },
  DesktopNetworksModal: { template: '<div />' }
}))
vi.mock('@/components/domain/ChangeImageModal.vue', () => ({
  default: { template: '<div />' }
}))
vi.mock('@/components/booking/BookingChangeAndStartModal.vue', () => ({
  default: { template: '<div />' }
}))

import { useNotificationModalStore } from '@/stores/notification-modal'
import DesktopsView from './DesktopsView.vue'

const jsonResponse = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' }
  })

const desktop = {
  id: 'dktp-1',
  name: 'Ubuntu Lab',
  description: '',
  type: 'persistent',
  status: 'Stopped',
  viewers: {},
  image: { id: 'i', type: 't' }
}

const requestedUrls: string[] = []

const fetchStub = vi.fn(async (request: Request) => {
  const url = request.url
  requestedUrls.push(url)
  if (url.includes('/items/notifications/user/start_desktop/modal')) {
    return jsonResponse(notificationsResponse.body, notificationsResponse.status)
  }
  if (url.includes('/items/desktops')) {
    return jsonResponse({ desktops: [desktop] })
  }
  return jsonResponse({})
})

const mountView = async () => {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = mount(DesktopsView, {
    shallow: true,
    global: {
      plugins: [[VueQueryPlugin, { queryClient }]],
      stubs: { DesktopCard: false, transition: false }
    }
  })
  await flushPromises()
  return wrapper
}

describe('DesktopsView start_desktop notifications', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.stubGlobal('fetch', fetchStub)
    fetchStub.mockClear()
    routerPush.mockClear()
    requestedUrls.length = 0
    notificationsResponse.status = 200
    notificationsResponse.body = {}
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    document.body.replaceChildren()
  })

  // Regression: the best-effort notification fetch that follows a SUCCESSFUL
  // desktop start must not reach the navigating response interceptor. Its
  // try/catch is powerless — the interceptor runs for every response, before
  // the ok/error split — so a 500 threw the user off the desktops list onto
  // /error/500 on every single start.
  it('does not navigate to the error page when the notification fetch returns 500', async () => {
    notificationsResponse.status = 500
    notificationsResponse.body = { description_code: 'internal_server_error' }

    const wrapper = await mountView()
    await wrapper.find('[data-test="desktop-start"]').trigger('click')
    await flushPromises()

    expect(requestedUrls.some((u) => u.includes('/start_desktop/modal'))).toBe(true)
    expect(routerPush).not.toHaveBeenCalled()
  })

  it('shows the notification modal when the notification fetch returns items', async () => {
    notificationsResponse.body = { notifications: [{ id: 'n1' }] }

    const wrapper = await mountView()
    await wrapper.find('[data-test="desktop-start"]').trigger('click')
    await flushPromises()

    const store = useNotificationModalStore()
    expect(store.open).toBe(true)
    expect(store.notifications).toHaveLength(1)
    expect(routerPush).not.toHaveBeenCalled()
  })
})

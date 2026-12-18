import { beforeEach, describe, expect, it, vi } from 'vitest'
import { shallowMount, flushPromises } from '@vue/test-utils'
import { reactive, ref } from 'vue'
import { createPinia, setActivePinia } from 'pinia'

import DesktopsView from './DesktopsView.vue'
import { DesktopCard } from '@/components/desktop-card'
import { AdvancedOptionsModal } from '@/components/desktop-card/advanced-options-modal'
import { DesktopsDataTable } from '@/components/desktops-data-table'

const desktop = { id: 'desktop-1', name: 'My desktop', status: 'Stopped', type: 'persistent' }

const route = reactive<{ params: Record<string, string> }>({ params: {} })

vi.mock('@tanstack/vue-query', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  useQuery: (options: { queryKey: string[] }) => ({
    data: ref(options.queryKey[0] === 'desktops' ? { desktops: [desktop] } : undefined),
    isPending: ref(false),
    isFetching: ref(false),
    isError: ref(false),
    error: ref(null)
  }),
  useQueryClient: () => ({ fetchQuery: vi.fn(), invalidateQueries: vi.fn() }),
  useMutation: () => ({
    mutate: vi.fn(),
    mutateAsync: vi.fn(),
    reset: vi.fn(),
    isPending: ref(false),
    isError: ref(false),
    error: ref(null),
    data: ref(undefined),
    variables: ref(undefined)
  })
}))

vi.mock('@/gen/oas/apiv4/@tanstack/vue-query.gen', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  getUserDesktopsOptions: () => ({ queryKey: ['desktops'] })
}))

vi.mock('@/composables/useFetchAndOpenViewer', () => ({
  useFetchAndOpenViewer: () => ({ mutate: vi.fn(), preferedViewers: ref({}) })
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ user: { user_id: 'user-1', role_id: 'user' } })
}))
vi.mock('@/stores/user', () => ({ useUserStore: () => ({}) }))
vi.mock('@/stores/notification-modal', () => ({
  useNotificationModalStore: () => ({ show: vi.fn() })
}))

vi.mock('vue-router', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  useRoute: () => route,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() })
}))

// The desktop cards import NoVNC.vue, and @novnc/novnc has no resolvable entry under vitest.
vi.mock('@/components/noVNC/NoVNC.vue', () => ({ default: { template: '<div />' } }))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (k: string) => k, d: () => 'D', te: () => true }),
  createI18n: () => ({ global: { locale: { value: 'en-US' }, t: (k: string) => k } })
}))

const mountView = async () => {
  // The confirmation screen renders the desktop card inside the EmptyState slot.
  const wrapper = shallowMount(DesktopsView, {
    global: { stubs: { EmptyState: { template: '<div><slot /></div>' } } }
  })
  await flushPromises()
  return wrapper
}

describe('DesktopsView advanced options', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.stubGlobal('scrollTo', vi.fn())
    sessionStorage.clear()
    route.params = {}
  })

  it('opens and closes the modal from the confirmation screen', async () => {
    route.params = { desktopId: desktop.id, action: 'desktop-created' }
    const wrapper = await mountView()
    const modal = wrapper.findComponent(AdvancedOptionsModal)
    expect(modal.exists()).toBe(true)
    expect(modal.props('open')).toBe(false)

    await wrapper.findComponent(DesktopCard).vm.$emit('show-storage-modal')
    expect(modal.props('open')).toBe(true)
    expect(modal.props('desktop')).toEqual(desktop)

    await modal.vm.$emit('close')
    expect(modal.props('open')).toBe(false)
  })

  it('still opens the modal from the desktops list', async () => {
    sessionStorage.setItem('desktops-view-mode:user-1', 'table')
    const wrapper = await mountView()

    await wrapper.findComponent(DesktopsDataTable).vm.$emit('show-storage-modal', desktop)
    const modal = wrapper.findComponent(AdvancedOptionsModal)
    expect(modal.props('open')).toBe(true)
    expect(modal.props('desktop')).toEqual(desktop)
  })
})

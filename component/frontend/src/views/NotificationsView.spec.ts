import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { computed, ref, type Ref } from 'vue'

// ── Reactive test state driving the mocked query ────────────────────────────
const notificationsData: Ref<any> = ref(null)
const notificationsError: Ref<any> = ref(null)
const notificationsPending = ref(false)

vi.mock('@tanstack/vue-query', () => ({
  useQuery: () => ({
    data: notificationsData,
    error: notificationsError,
    isError: computed(() => notificationsError.value != null),
    isPending: notificationsPending
  })
}))

// The layout this view mounts under reads the user config, so the generated
// module needs that option too or the mount throws before anything renders.
vi.mock('@/gen/oas/apiv4/@tanstack/vue-query.gen', () => ({
  getUserNotificationTriggerDisplayOptions: () => ({ queryKey: ['notifications'] }),
  getUserConfigOptions: () => ({ queryKey: ['user-config'] })
}))

vi.mock('@/gen/oas/apiv4', () => ({
  NotificationDisplayEnum: { FULLPAGE: 'fullpage' }
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { trigger: 'login' } })
}))

vi.mock('@/router', () => ({
  default: { push: vi.fn() }
}))

// `te` only knows the keys registered below, mirroring a locale file that has
// no entry for an unknown backend description_code.
const knownKeys = new Set<string>()
vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (k: string) => k,
    te: (k: string) => knownKeys.has(k)
  }),
  // @/lib/i18n.ts (pulled in transitively) calls createI18n at module load and
  // reads i18n.global.{locale.value,t}.
  createI18n: () => ({
    global: { locale: { value: 'en-US' }, t: (k: string) => k }
  })
}))

vi.mock('@/components/ui/skeleton', () => ({
  Skeleton: { template: '<div data-test="skeleton" />' }
}))
vi.mock('@/components/ui/button', () => ({
  Button: { template: '<button data-test="btn"><slot /></button>' }
}))
vi.mock('@/components/ui/alert', () => ({
  Alert: { template: '<div data-test="alert"><slot /></div>' },
  AlertTitle: { template: '<div data-test="alert-title"><slot /></div>' },
  AlertDescription: { template: '<div data-test="alert-description"><slot /></div>' }
}))
vi.mock('@/components/notification', () => ({
  NotificationList: {
    props: ['notifications'],
    template: '<div data-test="notification-list">{{ notifications.length }}</div>'
  }
}))
vi.mock('@/components/icon', () => ({
  Icon: { template: '<span data-test="icon" />' }
}))

import NotificationsView from './NotificationsView.vue'

describe('NotificationsView', () => {
  beforeEach(() => {
    notificationsData.value = null
    notificationsError.value = null
    notificationsPending.value = false
    knownKeys.clear()
  })

  afterEach(() => {
    document.body.replaceChildren()
  })

  it('renders the generic error alert when the query rejects with a non-JSON body string', async () => {
    notificationsError.value = '<html>502 Bad Gateway</html>'
    const wrapper = mount(NotificationsView)
    await flushPromises()

    expect(wrapper.find('[data-test="alert"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="alert-description"]').text()).toBe(
      'views.notifications.error.generic'
    )
  })

  it('renders the translated description_code when the error is a structured payload', async () => {
    knownKeys.add('notification_not_found')
    notificationsError.value = { description_code: 'notification_not_found' }
    const wrapper = mount(NotificationsView)
    await flushPromises()

    expect(wrapper.find('[data-test="alert-description"]').text()).toBe('notification_not_found')
  })

  it('renders the notification list when the query resolves', async () => {
    notificationsData.value = { notifications: [{ id: 'n1' }, { id: 'n2' }] }
    const wrapper = mount(NotificationsView)
    await flushPromises()

    expect(wrapper.find('[data-test="notification-list"]').text()).toBe('2')
  })
})

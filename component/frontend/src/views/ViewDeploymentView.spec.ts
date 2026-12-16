import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { h } from 'vue'

import { TooltipProvider } from '@/components/ui/tooltip'
import { i18n } from '@/lib/i18n'

const info = vi.hoisted(() => ({ needs_booking: false, can_book: false }))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ user: { user_id: 'me', role_id: 'advanced' } })
}))

vi.mock('vue-router', async (importOriginal) => {
  const { RouterLinkStub } = await import('@vue/test-utils')
  return {
    ...(await importOriginal<typeof import('vue-router')>()),
    RouterLink: RouterLinkStub,
    useRoute: () => ({ params: { deploymentId: 'dep1' } }),
    useRouter: () => ({ push: vi.fn() })
  }
})

vi.mock('@/gen/oas/apiv4/client.gen', () => ({
  client: {
    get: vi.fn(async () => ({
      data: {
        info: {
          id: 'dep1',
          name: 'GPU lab',
          tag_visible: true,
          user: { id: 'me', name: 'Me', username: 'me' },
          owner: { id: 'me', name: 'Me', username: 'me' },
          user_permissions: [],
          ...info
        },
        desktops: []
      },
      error: undefined
    })),
    getConfig: () => ({ baseUrl: 'http://test' })
  }
}))

vi.mock('@/components/noVNC/NoVNC.vue', () => ({ default: { render: () => null } }))

import ViewDeploymentView from './ViewDeploymentView.vue'

enableAutoUnmount(afterEach)

async function bookingLinks() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = mount(TooltipProvider, {
    slots: { default: () => h(ViewDeploymentView) },
    global: { plugins: [i18n, [VueQueryPlugin, { queryClient }]] },
    attachTo: document.body
  })
  await flushPromises()
  return wrapper
    .findAllComponents(RouterLinkStub)
    .map((link) => link.props('to'))
    .filter((to) => typeof to === 'object' && to.name === 'booking')
}

describe('ViewDeploymentView', () => {
  beforeEach(() => {
    i18n.global.locale.value = 'en-US'
  })

  it.each([
    [true, true, 1],
    [true, false, 0],
    [false, true, 0]
  ])('needs_booking=%s can_book=%s shows %i book buttons', async (needs, can, buttons) => {
    Object.assign(info, { needs_booking: needs, can_book: can })

    expect(await bookingLinks()).toEqual(
      Array(buttons).fill({ name: 'booking', params: { type: 'deployment', id: 'dep1' } })
    )
  })
})

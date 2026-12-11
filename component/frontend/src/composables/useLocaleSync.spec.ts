import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { mount } from '@vue/test-utils'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'

const mocks = vi.hoisted(() => ({
  userDetails: { lang: null as string | null },
  loginConfig: null as { locale?: { default?: string | null; hide?: boolean } | null } | null,
  loginConfigError: null as unknown,
  setLocale: vi.fn(),
  browserLocale: vi.fn<() => unknown>(() => undefined),
  mutationFn: vi.fn()
}))

vi.mock('@/gen/oas/apiv4/@tanstack/vue-query.gen', () => ({
  getUserDetailsOptions: () => ({
    queryKey: ['getUserDetails'],
    queryFn: () => Promise.resolve(mocks.userDetails)
  }),
  apiV4LoginConfigOptions: () => ({
    queryKey: ['apiV4LoginConfig'],
    queryFn: () =>
      mocks.loginConfigError
        ? Promise.reject(mocks.loginConfigError)
        : Promise.resolve(mocks.loginConfig)
  }),
  setUserLanguageMutation: () => ({ mutationFn: mocks.mutationFn })
}))

vi.mock('@/lib/i18n', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/lib/i18n')>()
  return { ...real, setLocale: mocks.setLocale, browserLocale: mocks.browserLocale }
})

import { Locale, i18n } from '@/lib/i18n'
import { useLocaleSync } from './useLocaleSync'

const Host = defineComponent({
  setup() {
    useLocaleSync()
    return () => h('div')
  }
})

const mountSync = (
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } }
  })
) => {
  mount(Host, { global: { plugins: [[VueQueryPlugin, { queryClient }], i18n] } })
}

describe('useLocaleSync', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    mocks.userDetails = { lang: null }
    mocks.loginConfig = { locale: null }
    mocks.loginConfigError = null
    mocks.browserLocale.mockReturnValue(undefined)
  })

  it('applies the saved language without saving it again', async () => {
    mocks.userDetails = { lang: 'ca' }

    mountSync()

    await vi.waitFor(() => expect(mocks.setLocale).toHaveBeenCalledWith('ca-ES'))
    expect(mocks.mutationFn).not.toHaveBeenCalled()
  })

  it('applies and saves the browser language when nothing is saved', async () => {
    mocks.browserLocale.mockReturnValue(Locale.Euskara)

    mountSync()

    await vi.waitFor(() =>
      expect(mocks.mutationFn).toHaveBeenCalledWith({ body: { lang: 'eu' } }, expect.anything())
    )
    expect(mocks.setLocale).toHaveBeenCalledWith('eu-ES')
    expect(mocks.mutationFn).toHaveBeenCalledTimes(1)
  })

  it('keeps and saves the language already applied before the browser one', async () => {
    localStorage.language = 'es-ES'
    mocks.browserLocale.mockReturnValue(Locale.Euskara)

    mountSync()

    await vi.waitFor(() =>
      expect(mocks.mutationFn).toHaveBeenCalledWith({ body: { lang: 'es' } }, expect.anything())
    )
    expect(mocks.setLocale).toHaveBeenCalledWith('es-ES')
    expect(mocks.setLocale).not.toHaveBeenCalledWith('eu-ES')
  })

  it('treats a failing login-config as no forced locale', async () => {
    mocks.userDetails = { lang: 'ca' }
    mocks.loginConfigError = new Error('down')

    mountSync()

    await vi.waitFor(() => expect(mocks.setLocale).toHaveBeenCalledWith('ca-ES'))
    expect(mocks.mutationFn).not.toHaveBeenCalled()
  })

  it('applies and saves the forced locale over a different saved one', async () => {
    mocks.userDetails = { lang: 'es' }
    mocks.loginConfig = { locale: { default: 'ca-ES', hide: true } }

    mountSync()

    await vi.waitFor(() =>
      expect(mocks.mutationFn).toHaveBeenCalledWith({ body: { lang: 'ca' } }, expect.anything())
    )
    expect(mocks.setLocale).toHaveBeenCalledWith('ca-ES')
    expect(mocks.mutationFn).toHaveBeenCalledTimes(1)
  })
})

// Reaching the app by client-side navigation (no reload) leaves login-config and
// the user details already in a fresh cache, like main.ts configures the real client.
const warmClient = () =>
  new QueryClient({
    defaultOptions: {
      queries: { staleTime: 30000, retry: false },
      mutations: { retry: false }
    }
  })

describe('useLocaleSync on a cache-warm navigation entry', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    mocks.userDetails = { lang: null }
    mocks.loginConfig = { locale: null }
    mocks.loginConfigError = null
    mocks.browserLocale.mockReturnValue(undefined)
  })

  it('applies and saves the forced locale when the cache is already warm', async () => {
    mocks.userDetails = { lang: 'es' }
    mocks.loginConfig = { locale: { default: 'ca-ES', hide: true } }
    const queryClient = warmClient()
    queryClient.setQueryData(['getUserDetails'], mocks.userDetails)
    queryClient.setQueryData(['apiV4LoginConfig'], mocks.loginConfig)

    mountSync(queryClient)

    await vi.waitFor(() => expect(mocks.setLocale).toHaveBeenCalledWith('ca-ES'))
    expect(mocks.mutationFn).toHaveBeenCalledWith({ body: { lang: 'ca' } }, expect.anything())
    expect(mocks.mutationFn).toHaveBeenCalledTimes(1)
  })

  it('applies and saves the browser language when the cache is already warm', async () => {
    mocks.browserLocale.mockReturnValue(Locale.Euskara)
    const queryClient = warmClient()
    queryClient.setQueryData(['getUserDetails'], mocks.userDetails)
    queryClient.setQueryData(['apiV4LoginConfig'], mocks.loginConfig)

    mountSync(queryClient)

    await vi.waitFor(() =>
      expect(mocks.mutationFn).toHaveBeenCalledWith({ body: { lang: 'eu' } }, expect.anything())
    )
    expect(mocks.setLocale).toHaveBeenCalledWith('eu-ES')
    expect(mocks.mutationFn).toHaveBeenCalledTimes(1)
  })

  it('applies the server language over a stale cached one and saves nothing', async () => {
    mocks.userDetails = { lang: 'ca' }
    const queryClient = warmClient()
    queryClient.setQueryData(['getUserDetails'], { lang: 'es' })
    queryClient.setQueryData(['apiV4LoginConfig'], mocks.loginConfig)

    mountSync(queryClient)

    await vi.waitFor(() => expect(mocks.setLocale).toHaveBeenCalledWith('ca-ES'))
    expect(mocks.mutationFn).not.toHaveBeenCalled()
  })
})

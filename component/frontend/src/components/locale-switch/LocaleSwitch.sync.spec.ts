import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'

const mocks = vi.hoisted(() => ({ mutationFn: vi.fn() }))

vi.mock('@/gen/oas/apiv4/@tanstack/vue-query.gen', () => ({
  setUserLanguageMutation: () => ({ mutationFn: mocks.mutationFn })
}))

// setLocale is async (it awaits a dynamic import before setting i18n and <html
// lang>), so here it is made controllable to choose the resolution order.
const pending: (() => void)[] = []
vi.mock('@/lib/i18n', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/lib/i18n')>()
  const setLocale = vi.fn(
    (loc: string) =>
      new Promise<void>((resolve) => {
        pending.push(() => {
          real.i18n.global.locale.value = loc
          document.documentElement.setAttribute('lang', loc)
          resolve()
        })
      })
  )
  return { ...real, setLocale }
})

import { Locale, i18n, setLocale } from '@/lib/i18n'
import LocaleSwitch from './LocaleSwitch.vue'

const mountSwitch = (props: Record<string, unknown> = {}) => {
  const queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
  return mount(LocaleSwitch, {
    props,
    attachTo: document.body,
    global: { plugins: [[VueQueryPlugin, { queryClient }], i18n] }
  })
}

// Drain the queued setLocale effects resolving the oldest (stale) call last, the
// order observed live when the profile is opened directly.
const settle = async () => {
  while (pending.length) {
    pending
      .splice(0)
      .reverse()
      .forEach((apply) => apply())
    await flushPromises()
  }
}

describe('LocaleSwitch does not revert the applied locale when mounted mid-sync', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    pending.length = 0
    i18n.global.locale.value = Locale.English
    document.documentElement.setAttribute('lang', Locale.English)
  })

  it('keeps the saved language the sync applies while the switch is mounting', async () => {
    // The switch mounts first, capturing the still-English locale.
    mountSwitch({ save: true })
    await flushPromises()

    // useLocaleSync then applies the saved language on top (it sets both the
    // locale and localStorage, as the composable does).
    setLocale(Locale.Català)
    localStorage.language = Locale.Català
    await flushPromises()

    // The switch's stale setLocale(English) resolves after the applied one.
    await settle()

    expect(i18n.global.locale.value).toBe(Locale.Català)
    expect(document.documentElement.getAttribute('lang')).toBe(Locale.Català)
    expect(localStorage.language).toBe(Locale.Català)
    expect(mocks.mutationFn).not.toHaveBeenCalled()
  })
})

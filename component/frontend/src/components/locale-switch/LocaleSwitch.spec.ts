import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'

const mocks = vi.hoisted(() => ({ mutationFn: vi.fn(), toastError: vi.fn() }))

vi.mock('@/components/ui/toast', () => ({ toast: { error: mocks.toastError } }))

vi.mock('@/gen/oas/apiv4/@tanstack/vue-query.gen', () => ({
  setUserLanguageMutation: () => ({ mutationFn: mocks.mutationFn })
}))

import { Select } from '@/components/ui/select'
import { Locale, i18n } from '@/lib/i18n'
import LocaleSwitch from './LocaleSwitch.vue'

const mountSwitch = (props: Record<string, unknown> = {}) => {
  const queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
  return mount(LocaleSwitch, {
    props,
    attachTo: document.body,
    global: { plugins: [[VueQueryPlugin, { queryClient }], i18n] }
  })
}

const pick = async (wrapper: ReturnType<typeof mountSwitch>, locale: Locale) => {
  wrapper.findComponent(Select).vm.$emit('update:modelValue', locale)
  await flushPromises()
}

describe('LocaleSwitch', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    i18n.global.locale.value = Locale.English
  })

  it('does not save the language just by mounting with save', async () => {
    mountSwitch({ save: true })
    await flushPromises()

    expect(mocks.mutationFn).not.toHaveBeenCalled()
  })

  it('saves the chosen language with its short code when save is set', async () => {
    const wrapper = mountSwitch({ save: true })
    await pick(wrapper, Locale.Català)

    await vi.waitFor(() =>
      expect(mocks.mutationFn).toHaveBeenCalledWith({ body: { lang: 'ca' } }, expect.anything())
    )
  })

  it('does not save the chosen language when save is not set', async () => {
    const wrapper = mountSwitch()
    await pick(wrapper, Locale.Català)

    expect(mocks.mutationFn).not.toHaveBeenCalled()
  })

  it('does not save when the global language changes by program', async () => {
    mountSwitch({ save: true })
    await flushPromises()

    i18n.global.locale.value = Locale.Català
    await flushPromises()

    expect(mocks.mutationFn).not.toHaveBeenCalled()
  })

  it('shows an error and goes back to the previous language when the save fails', async () => {
    mocks.mutationFn.mockRejectedValueOnce(new Error('down'))
    const wrapper = mountSwitch({ save: true })
    await pick(wrapper, Locale.Català)

    await vi.waitFor(() => expect(mocks.toastError).toHaveBeenCalledTimes(1))
    await vi.waitFor(() => expect(i18n.global.locale.value).toBe(Locale.English))
    expect(localStorage.language).toBe(Locale.English)
  })

  it('keeps the new language and shows no error when the save works', async () => {
    mocks.mutationFn.mockResolvedValueOnce({ id: 'u1' })
    const wrapper = mountSwitch({ save: true })
    await pick(wrapper, Locale.Català)

    await vi.waitFor(() => expect(mocks.mutationFn).toHaveBeenCalled())
    await vi.waitFor(() => expect(i18n.global.locale.value).toBe(Locale.Català))
    await flushPromises()
    expect(mocks.toastError).not.toHaveBeenCalled()
  })
})

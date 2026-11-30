import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'

const { mutateCalls, pushMock } = vi.hoisted(() => ({
  mutateCalls: [] as { vars: Record<string, unknown>; opts: Record<string, unknown> }[],
  pushMock: vi.fn()
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { templateId: 'template-1' } }),
  useRouter: () => ({ push: pushMock }),
  onBeforeRouteLeave: () => undefined
}))

vi.mock('vue-i18n', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-i18n')>()
  return {
    ...actual,
    useI18n: () => ({
      t: (k: string) => k,
      te: () => false,
      d: (v: unknown) => v,
      locale: ref('en-US')
    })
  }
})

vi.mock('@tanstack/vue-query', () => ({
  useQuery: () => ({
    data: ref(undefined),
    isPending: ref(false),
    isError: ref(false),
    error: ref(undefined)
  }),
  useMutation: (opts: Record<string, unknown>) => ({
    mutate: (vars: Record<string, unknown>) => mutateCalls.push({ vars, opts }),
    mutateAsync: async (vars: Record<string, unknown>) => mutateCalls.push({ vars, opts }),
    isPending: ref(false)
  }),
  useQueryClient: () => ({
    invalidateQueries: vi.fn(),
    removeQueries: vi.fn(),
    setQueryData: vi.fn(),
    setQueryDefaults: vi.fn(),
    getQueryData: () => undefined
  })
}))

vi.mock('@/gen/oas/apiv4/@tanstack/vue-query.gen', () => ({
  getTemplateDetailsOptions: () => ({}),
  getTemplateDetailsQueryKey: () => [],
  getTemplateInfoQueryKey: () => [],
  updateTemplateMutation: () => ({}),
  getDesktopImagesOptions: () => ({}),
  getDesktopImagesQueryKey: () => [],
  editDesktopMutation: () => ({}),
  getDesktopInfoQueryKey: () => []
}))

vi.mock('@/components/domain/DomainInfoSection.vue', () => ({
  default: {
    name: 'DomainInfoSection',
    inheritAttrs: false,
    emits: ['change-image', 'update:kind'],
    setup(_props: unknown, { expose }: { expose: (api: Record<string, unknown>) => void }) {
      expose({
        isValid: true,
        isDirty: false,
        values: { name: 'tpl' },
        getFormData: () => ({ name: 'tpl', description: '' })
      })
      return {}
    },
    template: `<button class="change-image-trigger" @click="$emit('change-image')">image</button>`
  }
}))

vi.mock('@/components/domain/DomainConfigurationSection.vue', () => ({
  default: {
    name: 'DomainConfigurationSection',
    inheritAttrs: false,
    setup(_props: unknown, { expose }: { expose: (api: Record<string, unknown>) => void }) {
      expose({
        isValid: true,
        isDirty: false,
        getFormData: () => ({ access: undefined, hardware: undefined }),
        reset: () => undefined,
        open: () => undefined
      })
      return {}
    },
    template: `<div class="config-section-stub" />`
  }
}))

vi.mock('@/components/form-header', () => ({
  FormHeader: {
    name: 'FormHeader',
    inheritAttrs: false,
    emits: ['next', 'previous', 'cancel'],
    setup(_props: unknown, { expose }: { expose: (api: Record<string, unknown>) => void }) {
      expose({ allowLeave: () => undefined })
      return {}
    },
    template: `<button class="form-next" @click="$emit('next')">save</button>`
  }
}))

vi.mock('@/components/ui/dialog', () => ({
  Dialog: {
    props: ['open'],
    emits: ['update:open'],
    template: `<div v-if="open"><slot /></div>`
  },
  DialogContent: { template: '<div><slot /></div>' },
  DialogHeader: { template: '<div><slot /></div>' },
  DialogFooter: { template: '<div><slot /></div>' },
  DialogTitle: { template: '<div><slot /></div>' },
  DialogDescription: { template: '<div><slot /></div>' }
}))

vi.mock('@/components/ui/button', () => ({
  Button: {
    props: ['disabled', 'hierarchy', 'icon'],
    emits: ['click'],
    template: `<button :data-h="hierarchy" :disabled="disabled || undefined" @click="$emit('click')"><slot /></button>`
  }
}))

vi.mock('@/components/icon', () => ({ Icon: { template: '<i />' } }))
vi.mock('@/components/icon/featured-outline', () => ({
  FeaturedIconOutline: { template: '<i />' }
}))

import EditTemplateView from './EditTemplateView.vue'

const openImageDialog = async (wrapper: ReturnType<typeof mount>) => {
  await wrapper.find('.change-image-trigger').trigger('click')
  await flushPromises()
}

const fileInput = (wrapper: ReturnType<typeof mount>) => wrapper.find('input[type="file"]')

const stageFile = async (wrapper: ReturnType<typeof mount>) => {
  const input = fileInput(wrapper)
  const file = new File(['hello'], 'logo.png', { type: 'image/png' })
  Object.defineProperty(input.element, 'files', { value: [file] })
  await input.trigger('change')
  // FileReader.readAsDataURL settles on a task, not a microtask.
  await vi.waitFor(() => {
    const save = saveButton(wrapper)
    expect(save.exists()).toBe(true)
    expect(save.attributes('disabled')).toBeUndefined()
  })
}

const saveButton = (wrapper: ReturnType<typeof mount>) => {
  const button = wrapper
    .findAll('button')
    .find(
      (b) =>
        b.attributes('data-h') === 'primary' &&
        b.text().includes('components.change-image-modal.save')
    )
  if (!button) throw new Error('change-image save button not found')
  return button
}

describe('EditTemplateView custom image upload', () => {
  beforeEach(() => {
    mutateCalls.length = 0
    pushMock.mockReset()
  })

  it('shows the upload control in the change-image dialog', async () => {
    const wrapper = mount(EditTemplateView)
    await flushPromises()

    await openImageDialog(wrapper)

    expect(fileInput(wrapper).exists()).toBe(true)
  })

  it('sends the staged file on save', async () => {
    const wrapper = mount(EditTemplateView)
    await flushPromises()

    await openImageDialog(wrapper)
    await stageFile(wrapper)
    await saveButton(wrapper).trigger('click')
    await flushPromises()

    await wrapper.find('.form-next').trigger('click')
    await flushPromises()

    expect(mutateCalls).toHaveLength(1)
    expect(mutateCalls[0].vars.path).toEqual({ template_id: 'template-1' })
    const body = mutateCalls[0].vars.body as { image: unknown }
    expect(body.image).toEqual({
      id: '',
      type: 'user',
      file: { data: 'aGVsbG8=', filename: 'logo.png' }
    })
  })
})

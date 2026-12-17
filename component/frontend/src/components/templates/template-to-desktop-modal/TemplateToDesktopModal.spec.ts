import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ref } from 'vue'

// --- query / mutation state the modal reads, controllable per test ---
const treeData = ref<unknown>(undefined)
const treeIsPending = ref(false)
const treeIsError = ref(false)
const treeError = ref<unknown>(null)
const convertIsPending = ref(false)
const convertIsError = ref(false)
const convertError = ref<unknown>(null)
const mutateMock = vi.fn()
const mutateAsyncMock = vi.fn()

vi.mock('@tanstack/vue-query', () => ({
  useQuery: () => ({
    data: treeData,
    isPending: treeIsPending,
    isError: treeIsError,
    error: treeError
  }),
  useMutation: () => ({
    mutate: mutateMock,
    mutateAsync: mutateAsyncMock,
    isPending: convertIsPending,
    isError: convertIsError,
    error: convertError
  })
}))

vi.mock('@/gen/oas/apiv4/@tanstack/vue-query.gen', () => ({
  getTemplateTreeOptions: () => ({}),
  convertTemplateToDesktopMutation: () => ({})
}))

vi.mock('@/lib/utils', () => ({
  cn: (...classes: unknown[]) => classes.flat().filter(Boolean).join(' '),
  copyToClipboard: vi.fn()
}))

// Stub DataTable so a derivative's name/user render as data, not via cell slots.
vi.mock('@/components/data-table', () => ({
  DataTable: {
    props: ['headers', 'rows', 'pageSize', 'isClickable', 'loading', 'cellClass'],
    template:
      '<div data-test="dt"><div v-for="(r, i) in rows" :key="i" data-test="dt-row">{{ r.kind }}|{{ r.name }}|{{ r.user }}</div></div>'
  }
}))

vi.mock('@/components/modal', () => ({
  Modal: {
    props: ['open', 'level', 'size', 'title'],
    emits: ['close'],
    template:
      '<div data-test="modal" :data-open="open" :data-size="size"><slot /><div data-test="footer"><slot name="footer" /></div></div>'
  }
}))

vi.mock('@/components/ui/alert', () => ({
  Alert: { template: '<div data-test="alert"><slot /></div>' },
  AlertTitle: { template: '<div><slot /></div>' },
  AlertDescription: { template: '<div><slot /></div>' }
}))

vi.mock('@/components/ui/button', () => ({
  Button: {
    props: ['disabled', 'hierarchy', 'type'],
    emits: ['click'],
    template: '<button :disabled="disabled" @click="$emit(\'click\')"><slot /></button>'
  }
}))

vi.mock('@/components/icon', () => ({ Icon: { template: '<i />' } }))
vi.mock('@/components/icon/featured-outline', () => ({
  FeaturedIconOutline: { template: '<i />' }
}))
vi.mock('@/components/ui/spinner', () => ({ Spinner: { template: '<i data-test="spinner" />' } }))
vi.mock('@/components/ui/skeleton', () => ({ Skeleton: { template: '<i />' } }))
vi.mock('@/components/ui/avatar', () => ({
  Avatar: { template: '<div><slot /></div>' },
  AvatarImage: { template: '<img />' },
  AvatarFallback: { template: '<div><slot /></div>' }
}))
vi.mock('@/components/avatar-label', () => ({
  AvatarLabel: { props: ['name'], template: '<span>{{ name }}</span>' }
}))
vi.mock('@/components/ui/context-menu', () => ({
  ContextMenu: { template: '<div><slot /></div>' },
  ContextMenuTrigger: { template: '<div><slot /></div>' },
  ContextMenuContent: { template: '<div><slot /></div>' },
  ContextMenuItem: { template: '<div><slot /></div>' }
}))
// Listeners fall through to the native input, so tests drive it with setValue.
vi.mock('@/components/input-field', () => ({
  InputField: { props: ['modelValue'], template: '<input data-test="name" :value="modelValue" />' }
}))
vi.mock('@/components/ui/field', () => ({
  Field: { template: '<div><slot /></div>' },
  FieldContent: { template: '<div><slot /></div>' },
  FieldDescription: { template: '<div><slot /></div>' },
  FieldError: {
    props: ['errors'],
    template:
      '<div data-test="field-error">{{ (errors ?? []).map((e) => e?.message ?? e).join(\' \') }}</div>'
  },
  FieldGroup: { template: '<div><slot /></div>' },
  FieldLabel: { template: '<label><slot /></label>' },
  FieldLegend: { template: '<div><slot /></div>' },
  FieldSeparator: { template: '<div />' },
  FieldSet: { template: '<div><slot /></div>' },
  FieldTitle: { template: '<div><slot /></div>' }
}))

vi.mock('@/composables/useFormSchema', () => ({ provideFormSchema: vi.fn() }))

import { i18n } from '@/lib/i18n'
import TemplateToDesktopModal from './TemplateToDesktopModal.vue'

const { t } = i18n.global

const mountModal = (templateName = 'My template') =>
  mount(TemplateToDesktopModal, {
    props: { open: true, templateId: 'tpl', templateName },
    global: { plugins: [i18n] }
  })

const convertible = () => ({
  domains: [{ id: 'tpl', kind: 'template', name: 'My template', user: 'me' }],
  deployments: [],
  pending: false,
  is_duplicated: false
})

const derivativesMessage = () =>
  t('components.templates.convert-to-desktop-modal.alert.description.dependencies')
const submitButton = (w: ReturnType<typeof mountModal>) =>
  w.findAll('[data-test="footer"] button')[1]

beforeEach(() => {
  treeData.value = undefined
  treeIsPending.value = false
  treeIsError.value = false
  treeError.value = null
  convertIsPending.value = false
  convertIsError.value = false
  convertError.value = null
  mutateMock.mockReset()
  mutateAsyncMock.mockReset()
})

describe('TemplateToDesktopModal', () => {
  it('lists the derivatives when the template cannot be converted', () => {
    treeData.value = {
      domains: [
        { id: 'tpl' },
        { id: 'd1', kind: 'desktop', name: 'Derived child one', user: 'carol' }
      ],
      deployments: [],
      pending: false,
      is_duplicated: false
    }

    const wrapper = mountModal()

    expect(wrapper.text()).toContain('Derived child one')
  })

  it('shows the API error when the conversion is refused', async () => {
    treeData.value = convertible()
    convertIsError.value = true
    convertError.value = { error: 'not_found', description_code: 'not_found' }

    const wrapper = mountModal()
    await flushPromises()

    expect(wrapper.text()).toContain(t('api.convert-template.errors.not_found'))
  })

  it('explains a disk that is not ready instead of blaming derivatives', async () => {
    treeData.value = convertible()
    convertIsError.value = true
    convertError.value = {
      error: 'precondition_required',
      description_code: 'storage_invalid_status_for_move'
    }

    const wrapper = mountModal()
    await flushPromises()

    expect(wrapper.text()).toContain(
      t('api.convert-template.errors.storage_invalid_status_for_move')
    )
    expect(wrapper.text()).not.toMatch(/has derivatives/i)
  })

  it('does not blame derivatives for an unknown precondition', async () => {
    treeData.value = convertible()
    convertIsError.value = true
    convertError.value = { error: 'precondition_required', description_code: 'something_new' }

    const wrapper = mountModal()
    await flushPromises()

    expect(wrapper.text()).toContain(t('api.convert-template.errors.precondition_required'))
    expect(wrapper.text()).not.toMatch(/has derivatives/i)
  })

  it("tells derivatives of other users apart from the caller's own", () => {
    treeData.value = { ...convertible(), domains: [{ id: 'tpl' }, {}], pending: true }

    const wrapper = mountModal()

    const pending = t('components.templates.convert-to-desktop-modal.alert.description.pending')
    expect(pending).not.toBe(derivativesMessage())
    expect(wrapper.text()).toContain(pending)
  })

  it("keeps the dialog narrow when no derivative is the caller's", () => {
    treeData.value = { ...convertible(), domains: [{ id: 'tpl' }, {}, {}], pending: true }

    const wrapper = mountModal()

    expect(wrapper.find('[data-test="modal"]').attributes('data-size')).toBe('lg')
    expect(wrapper.find('[data-test="dt"]').exists()).toBe(false)
  })

  it("widens the dialog for a table of the caller's derivatives", () => {
    treeData.value = {
      ...convertible(),
      domains: [{ id: 'tpl' }, { id: 'd1', kind: 'desktop', name: 'Mine', user: 'me' }]
    }

    const wrapper = mountModal()

    expect(wrapper.find('[data-test="modal"]').attributes('data-size')).toBe('5xl')
  })

  describe('new name', () => {
    it.each([
      ['shorter than 4 characters', 'abc', 'min-length'],
      ['longer than 50 characters', 'x'.repeat(51), 'max-length'],
      ['blank', '   ', 'required']
    ])('refuses a name %s', async (_case, name, rule) => {
      treeData.value = convertible()
      const wrapper = mountModal()

      await wrapper.find('[data-test="name"]').setValue(name)
      await flushPromises()

      const error = wrapper.find('[data-test="field-error"]')
      expect(error.exists()).toBe(true)
      expect(error.text()).toContain(
        t(`components.form.validation.${rule}`, {
          field: t('components.templates.convert-to-desktop-modal.form.name.label'),
          min: 4,
          max: 50
        })
      )
      expect(submitButton(wrapper).attributes('disabled')).toBeDefined()

      await submitButton(wrapper).trigger('click')
      await wrapper.find('form').trigger('submit')
      await flushPromises()
      expect(mutateAsyncMock).not.toHaveBeenCalled()
    })

    it('keeps an invalid seeded name from being submitted', async () => {
      treeData.value = convertible()
      const wrapper = mountModal('abc')

      expect(submitButton(wrapper).attributes('disabled')).toBeDefined()
      await wrapper.find('form').trigger('submit')
      await flushPromises()

      expect(mutateAsyncMock).not.toHaveBeenCalled()
    })

    it('sends the trimmed name', async () => {
      treeData.value = convertible()
      const wrapper = mountModal()

      await wrapper.find('[data-test="name"]').setValue('  New desktop  ')
      await flushPromises()
      expect(wrapper.find('[data-test="field-error"]').exists()).toBe(false)

      await submitButton(wrapper).trigger('click')
      await flushPromises()

      expect(mutateAsyncMock).toHaveBeenCalledTimes(1)
      expect(mutateAsyncMock).toHaveBeenCalledWith({
        path: { template_id: 'tpl' },
        body: { name: 'New desktop' }
      })
    })
  })
})

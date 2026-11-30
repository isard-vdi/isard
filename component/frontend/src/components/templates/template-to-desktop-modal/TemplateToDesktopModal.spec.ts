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

// describeApiError is how every apiv4 error renders; a sentinel keeps this about showing it.
vi.mock('@/lib/api-errors', () => ({
  describeApiError: () => 'CONVERT_API_ERROR',
  describeApiErrors: () => ['CONVERT_API_ERROR'],
  apiErrorCodes: () => [],
  describeErrorCode: () => 'CONVERT_API_ERROR',
  errorCodeKey: () => 'generic',
  isNameConflictError: () => false,
  newDesktopErrorKey: () => 'generic'
}))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${Object.values(params).join(',')}` : key,
    d: (value: unknown) => value,
    te: () => true
  })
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
      '<div data-test="modal" :data-open="open"><slot /><div data-test="footer"><slot name="footer" /></div></div>'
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
vi.mock('@/components/input-field', () => ({
  InputField: { props: ['modelValue'], template: '<input />' }
}))
vi.mock('@/components/ui/field', () => ({
  Field: { template: '<div><slot /></div>' },
  FieldContent: { template: '<div><slot /></div>' },
  FieldDescription: { template: '<div><slot /></div>' },
  FieldError: { template: '<div><slot /></div>' },
  FieldGroup: { template: '<div><slot /></div>' },
  FieldLabel: { template: '<label><slot /></label>' },
  FieldLegend: { template: '<div><slot /></div>' },
  FieldSeparator: { template: '<div />' },
  FieldSet: { template: '<div><slot /></div>' },
  FieldTitle: { template: '<div><slot /></div>' }
}))

vi.mock('@tanstack/vue-form', () => ({
  useForm: () => ({
    Field: {
      template:
        "<div><slot :field=\"{ name: 'name', state: { value: '', meta: { isTouched: false, isValid: true, errors: [] } }, handleBlur: () => {}, handleChange: () => {} }\" /></div>"
    },
    handleSubmit: vi.fn()
  })
}))
vi.mock('@/composables/useFormSchema', () => ({ provideFormSchema: vi.fn() }))

import TemplateToDesktopModal from './TemplateToDesktopModal.vue'

const mountModal = () =>
  mount(TemplateToDesktopModal, {
    props: { open: true, templateId: 'tpl', templateName: 'My template' }
  })

beforeEach(() => {
  treeData.value = undefined
  treeIsPending.value = false
  treeIsError.value = false
  treeError.value = null
  convertIsPending.value = false
  convertIsError.value = false
  convertError.value = null
  mutateMock.mockReset()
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
    treeData.value = {
      domains: [{ id: 'tpl' }],
      deployments: [],
      pending: false,
      is_duplicated: false
    }
    convertIsError.value = true
    convertError.value = { description_code: 'template_has_derivatives' }

    const wrapper = mountModal()
    await flushPromises()

    expect(wrapper.text()).toContain('CONVERT_API_ERROR')
  })
})

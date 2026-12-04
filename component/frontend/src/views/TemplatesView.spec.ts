import { beforeEach, describe, expect, it, vi } from 'vitest'
import { shallowMount, flushPromises } from '@vue/test-utils'
import { ref, type Ref } from 'vue'

import TemplatesView from './TemplatesView.vue'
import { TemplateDataTable } from '@/components/data-table'

const activeTab: Ref<'user' | 'shared'> = ref('shared')
const userTemplates: Ref<{ templates: object[] }> = ref({ templates: [] })
const sharedTemplates: Ref<{ templates: object[] }> = ref({ templates: [] })

let useQueryCallIndex = 0

vi.mock('@tanstack/vue-query', () => ({
  // Order matches TemplatesView.vue: (0) user templates, (1) shared templates.
  useQuery: () => {
    const idx = useQueryCallIndex++
    return {
      data: idx === 0 ? userTemplates : sharedTemplates,
      isPending: ref(false),
      isFetching: ref(false),
      isError: ref(false),
      error: ref(null)
    }
  },
  useQueryClient: () => ({ fetchQuery: vi.fn(), invalidateQueries: vi.fn() }),
  useMutation: () => ({ mutate: vi.fn(), mutateAsync: vi.fn(), isPending: ref(false) })
}))

vi.mock('@/gen/oas/apiv4/@tanstack/vue-query.gen', () => ({
  getUserTemplatesOptions: () => ({ queryKey: ['user'] }),
  getUserSharedTemplatesOptions: () => ({ queryKey: ['shared'] }),
  checkQuotaNewTemplateOptions: () => ({ queryKey: ['quota'] }),
  getUserDesktopsOptions: () => ({ queryKey: ['desktops'] }),
  updateTemplateAllowedMutation: () => ({}),
  getTemplateAllowedQueryKey: () => ['allowed']
}))

vi.mock('@/composables/useOwnershipTab', () => ({
  useOwnershipTab: () => ({ activeTab, isResolving: ref(false) })
}))

vi.mock('@/stores/user', () => ({ useUserStore: () => ({}) }))

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (k: string) => k, d: () => 'D' }),
  createI18n: () => ({ global: { locale: { value: 'en-US' }, t: (k: string) => k } })
}))

const template = (id: string, status?: string) => ({
  id,
  name: id,
  description: '',
  status,
  enabled: true,
  user: { name: 'owner' },
  image: { url: '' }
})

const mountView = async () => {
  useQueryCallIndex = 0
  const wrapper = shallowMount(TemplatesView, { global: { renderStubDefaultSlot: true } })
  await flushPromises()
  return wrapper.findComponent(TemplateDataTable)
}

describe('TemplatesView shared tab', () => {
  beforeEach(() => {
    activeTab.value = 'shared'
    userTemplates.value = { templates: [] }
  })

  it('does not list shared templates that are being created', async () => {
    sharedTemplates.value = {
      templates: [
        template('creating', 'CreatingTemplate'),
        template('stopped', 'Stopped'),
        template('failed', 'Failed'),
        template('legacy')
      ]
    }
    const table = await mountView()
    expect(table.props('rows').map((row: { id: string }) => row.id)).toEqual([
      'stopped',
      'failed',
      'legacy'
    ])
    expect(table.props('totalRows')).toBe(3)
  })

  it('counts no templates, so the first-run view shows, when all are being created', async () => {
    sharedTemplates.value = { templates: [template('creating', 'CreatingTemplate')] }
    const table = await mountView()
    expect(table.props('totalRows')).toBe(0)
    expect(table.props('rows')).toEqual([])
  })
})

describe('TemplatesView user tab', () => {
  it('still lists owned templates that are being created', async () => {
    activeTab.value = 'user'
    userTemplates.value = {
      templates: [template('creating', 'CreatingTemplate'), template('stopped', 'Stopped')]
    }
    const table = await mountView()
    expect(table.props('rows').map((row: { id: string }) => row.id)).toEqual([
      'creating',
      'stopped'
    ])
    expect(table.props('totalRows')).toBe(2)
  })
})

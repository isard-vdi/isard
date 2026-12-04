import { beforeEach, describe, expect, it, vi } from 'vitest'
import { shallowMount, flushPromises } from '@vue/test-utils'
import { ref, type Ref } from 'vue'

import TemplatesList from './TemplatesList.vue'
import { TemplateDataTable } from '@/components/data-table'

const activeTab: Ref<'user' | 'shared'> = ref('shared')
const userTemplates: Ref<{ templates: object[] }> = ref({ templates: [] })
const sharedTemplates: Ref<{ templates: object[] }> = ref({ templates: [] })

let useQueryCallIndex = 0

vi.mock('@tanstack/vue-query', () => ({
  // Order matches TemplatesList.vue: (0) user, (1) user templates, (2) shared templates.
  useQuery: () => {
    const idx = useQueryCallIndex++
    const data = [ref({ role: 'advanced' }), userTemplates, sharedTemplates][idx]
    return {
      data,
      isPending: ref(false),
      isError: ref(false),
      error: ref(null),
      isEnabled: ref(true)
    }
  },
  useQueryClient: () => ({ fetchQuery: vi.fn() })
}))

vi.mock('@/gen/oas/apiv4/@tanstack/vue-query.gen', () => ({
  getUserOptions: () => ({ queryKey: ['me'] }),
  getUserTemplatesOptions: () => ({ queryKey: ['user'] }),
  getUserSharedTemplatesOptions: () => ({ queryKey: ['shared'] })
}))

vi.mock('@/composables/useOwnershipTab', () => ({
  useOwnershipTab: () => ({ activeTab, isResolving: ref(false) })
}))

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

const mountList = async () => {
  useQueryCallIndex = 0
  const wrapper = shallowMount(TemplatesList, {
    props: { selectable: true },
    global: { renderStubDefaultSlot: true }
  })
  await flushPromises()
  return wrapper.findComponent(TemplateDataTable)
}

const ids = (table: Awaited<ReturnType<typeof mountList>>) =>
  table.props('rows').map((row: { id: string }) => row.id)

describe('TemplatesList shared tab', () => {
  beforeEach(() => {
    activeTab.value = 'shared'
    userTemplates.value = { templates: [] }
  })

  it('does not offer shared templates that are being created', async () => {
    sharedTemplates.value = {
      templates: [
        template('creating', 'CreatingTemplate'),
        template('stopped', 'Stopped'),
        template('failed', 'Failed'),
        template('legacy')
      ]
    }
    expect(ids(await mountList())).toEqual(['stopped', 'failed', 'legacy'])
  })

  it('keeps a failed shared template listed as failed and not pickable', async () => {
    sharedTemplates.value = { templates: [template('failed', 'Failed')] }
    const table = await mountList()
    const [row] = table.props('rows')
    expect(table.props('isRowDisabled')(row)).toBe(true)
    expect(table.props('rowCellClass')(row)).toContain('bg-error-25')
  })
})

describe('TemplatesList user tab', () => {
  it('still lists owned templates that are being created', async () => {
    activeTab.value = 'user'
    userTemplates.value = {
      templates: [template('creating', 'CreatingTemplate'), template('stopped', 'Stopped')]
    }
    expect(ids(await mountList())).toEqual(['creating', 'stopped'])
  })
})

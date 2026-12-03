import { describe, expect, it, vi } from 'vitest'
import { shallowMount, flushPromises } from '@vue/test-utils'
import { ref, type Ref } from 'vue'

import RecycleBinEntryView from './RecycleBinEntryView.vue'
import { RestoreModal, DeleteModal } from '@/components/recycle-bin'
import { TooltipContent } from '@/components/ui/tooltip'

// Entries created by webapp > Domains > Desktops > Global actions > Delete
// (RecycleBinBulk) carry item_type 'bulk' and no item_name.
const BULK_NAME_KEY = 'views.recycle-bin.bulk-name'

const entry: Ref<object | undefined> = ref(undefined)

vi.mock('@tanstack/vue-query', () => ({
  useQuery: () => ({
    data: entry,
    isPending: ref(false),
    isError: ref(false),
    error: ref(null)
  })
}))

vi.mock('@/gen/oas/apiv4/@tanstack/vue-query.gen', () => ({
  getRecycleBinOptions: () => ({ queryKey: ['entry'] })
}))

vi.mock('vue-router', () => ({
  RouterLink: { template: '<a><slot /></a>' },
  useRoute: () => ({ params: { recycleBinId: 'rb-1' } }),
  useRouter: () => ({ push: vi.fn() })
}))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (k: string, p?: object) => (p ? `${k}:${JSON.stringify(p)}` : k),
    te: () => true,
    d: () => 'D',
    locale: ref('en-US')
  }),
  createI18n: () => ({ global: { locale: { value: 'en-US' }, t: (k: string) => k } })
}))

const IconStub = { props: ['name'], template: '<i :data-icon="name" />' }

const mountView = async (value: object) => {
  entry.value = value
  const wrapper = shallowMount(RecycleBinEntryView, {
    global: { renderStubDefaultSlot: true, stubs: { Icon: IconStub } }
  })
  await flushPromises()
  return wrapper
}

const rbEntry = (itemType: string, itemName: string | null) => ({
  id: 'rb-1',
  item_type: itemType,
  item_name: itemName,
  size: 0,
  desktops: [],
  templates: [],
  deployments: [],
  storages: [],
  last: { time: 1_700_000_000 }
})

describe('RecycleBinEntryView bulk entry', () => {
  it('shows a name in the header for a bulk entry without item_name', async () => {
    const wrapper = await mountView(rbEntry('bulk', null))

    expect(wrapper.find('h2').text()).toBe(BULK_NAME_KEY)
  })

  it('does not give a bulk entry the template icon in the header', async () => {
    const wrapper = await mountView(rbEntry('bulk', null))

    const icon = wrapper.find('h2 [data-icon]').attributes('data-icon')
    expect(icon).toBeTruthy()
    expect(icon).not.toBe('colors')
  })

  it('names a bulk entry in the restore and delete modals', async () => {
    const wrapper = await mountView(rbEntry('bulk', null))

    expect(wrapper.findComponent(RestoreModal).props('itemName')).toBe(BULK_NAME_KEY)
    expect(wrapper.findComponent(DeleteModal).props('itemName')).toBe(BULK_NAME_KEY)
  })

  it('keeps the name and desktop icon of a single-desktop entry', async () => {
    const wrapper = await mountView(rbEntry('desktop', 'my-desktop'))

    expect(wrapper.find('h2').text()).toBe('my-desktop')
    expect(wrapper.find('h2 [data-icon]').attributes('data-icon')).toBe('monitor-02')
  })
})

describe('RecycleBinEntryView bulk entry listing its desktops', () => {
  const desktops = ['ubuntu-01', 'win11-lab', 'kali'].map((name) => ({
    id: name,
    name,
    username: 'owner',
    category: { name: 'cat' },
    group: { name: 'grp' },
    accessed: 0
  }))
  const bulk = () => ({ ...rbEntry('bulk', null), desktops })

  it('names the entry after its desktops with a tooltip listing all of them', async () => {
    const wrapper = await mountView(bulk())

    expect(wrapper.find('h2').text()).toBe(
      `${BULK_NAME_KEY}-more:{"names":"ubuntu-01, win11-lab","count":1}`
    )
    expect(wrapper.find('h2').findComponent(TooltipContent).props('subtitle')).toBe(
      'ubuntu-01, win11-lab, kali'
    )
  })

  it('hands the desktop names to the restore modal', async () => {
    const wrapper = await mountView(bulk())

    expect(wrapper.findComponent(RestoreModal).props('desktopNames')).toEqual([
      'ubuntu-01',
      'win11-lab',
      'kali'
    ])
  })

  it('hands the desktop names to the delete modal', async () => {
    const wrapper = await mountView(bulk())

    expect(wrapper.findComponent(DeleteModal).props('desktopNames')).toEqual([
      'ubuntu-01',
      'win11-lab',
      'kali'
    ])
  })

  it('uses the desktop icon for a bulk of a single desktop', async () => {
    const wrapper = await mountView({ ...rbEntry('bulk', null), desktops: desktops.slice(0, 1) })

    expect(wrapper.find('h2 [data-icon]').attributes('data-icon')).toBe('monitor-02')
  })
})

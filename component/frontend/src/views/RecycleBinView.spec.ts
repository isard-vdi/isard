import { beforeEach, describe, expect, it, vi } from 'vitest'
import { shallowMount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { ref, type Ref } from 'vue'

import RecycleBinView from './RecycleBinView.vue'
import { SearchInput } from '@/components/page'
import { DropdownButton } from '@/components/dropdown-button'
import { RestoreModal, DeleteModal } from '@/components/recycle-bin'
import { TooltipContent } from '@/components/ui/tooltip'

// Entries created by webapp > Domains > Desktops > Global actions > Delete
// (RecycleBinBulk) carry item_type 'bulk' and no item_name.
const BULK_NAME_KEY = 'views.recycle-bin.bulk-name'

const cutoff: Ref<unknown> = ref({ recycle_bin_cutoff_time: null })
const items: Ref<{ entries: object[] }> = ref({ entries: [] })

let useQueryCallIndex = 0

vi.mock('@tanstack/vue-query', () => ({
  // Order matches RecycleBinView.vue: (0) cutoff time, (1) entries.
  useQuery: () => {
    const idx = useQueryCallIndex++
    return {
      data: idx === 0 ? cutoff : items,
      isPending: ref(false),
      isError: ref(false),
      error: ref(null)
    }
  },
  useMutation: () => ({ mutate: vi.fn(), isPending: ref(false) })
}))

vi.mock('@/gen/oas/apiv4/@tanstack/vue-query.gen', () => ({
  getRecycleBinCutoffTimeOptions: () => ({ queryKey: ['cutoff'] }),
  getRecycleBinItemCountUserOptions: () => ({ queryKey: ['items'] }),
  emptyRecycleBinMutation: () => ({})
}))

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (k: string, p?: object) => (p ? `${k}:${JSON.stringify(p)}` : k),
    te: () => true,
    d: () => 'D',
    locale: ref('en-US')
  }),
  createI18n: () => ({ global: { locale: { value: 'en-US' }, t: (k: string) => k } })
}))

const entry = (id: string, itemType: string, itemName: string | null) => ({
  id,
  item_type: itemType,
  item_name: itemName,
  size: 0,
  desktops: 1,
  agent_name: 'admin',
  last: { time: 1_700_000_000 }
})

const bulkEntry = entry('rb-bulk', 'bulk', null)
const desktopEntry = entry('rb-desktop', 'desktop', 'my-desktop')

// Renders the name and actions cells for every row the view hands the table.
const DataTableStub = {
  props: ['rows'],
  template: `
    <div>
      <div v-for="row in rows" :key="row.id" :data-row="row.id">
        <slot name="cell-item_name" :row="row" />
        <slot name="cell-actions" :row="row" />
      </div>
    </div>`
}

const IconStub = { props: ['name'], template: '<i :data-icon="name" />' }

// The search field lives in the toolbar's named #search slot.
const PageToolbarStub = { template: '<div><slot name="search" /></div>' }

const mountView = async () => {
  useQueryCallIndex = 0
  const wrapper = shallowMount(RecycleBinView, {
    global: {
      renderStubDefaultSlot: true,
      stubs: { DataTable: DataTableStub, Icon: IconStub, PageToolbar: PageToolbarStub }
    }
  })
  await flushPromises()
  return wrapper
}

const row = (wrapper: VueWrapper, id: string) => wrapper.find(`[data-row="${id}"]`)

describe('RecycleBinView bulk entries', () => {
  beforeEach(() => {
    items.value = { entries: [bulkEntry, desktopEntry] }
  })

  it('shows a name for a bulk entry that has no item_name', async () => {
    const wrapper = await mountView()

    expect(row(wrapper, 'rb-bulk').find('span.font-semibold').text()).toBe(BULK_NAME_KEY)
  })

  it('does not give a bulk entry the template icon', async () => {
    const wrapper = await mountView()

    const icon = row(wrapper, 'rb-bulk').find('[data-icon]').attributes('data-icon')
    expect(icon).toBeTruthy()
    expect(icon).not.toBe('colors')
  })

  it('finds a bulk entry when searching by its displayed name', async () => {
    const wrapper = await mountView()

    wrapper.findComponent(SearchInput).vm.$emit('update:modelValue', BULK_NAME_KEY)
    await flushPromises()

    expect(row(wrapper, 'rb-bulk').exists()).toBe(true)
    expect(row(wrapper, 'rb-desktop').exists()).toBe(false)
  })

  it('names a bulk entry in the restore and delete modals', async () => {
    const wrapper = await mountView()
    const menu = row(wrapper, 'rb-bulk').findComponent(DropdownButton).props('menuContent') as {
      onClick: () => void
    }[]

    menu[0].onClick()
    await flushPromises()
    expect(wrapper.findComponent(RestoreModal).props('itemName')).toBe(BULK_NAME_KEY)

    menu[1].onClick()
    await flushPromises()
    expect(wrapper.findComponent(DeleteModal).props('itemName')).toBe(BULK_NAME_KEY)
  })

  it('keeps the name and desktop icon of a single-desktop entry', async () => {
    const wrapper = await mountView()
    const desktopRow = row(wrapper, 'rb-desktop')

    expect(desktopRow.find('span.font-semibold').text()).toBe('my-desktop')
    expect(desktopRow.find('[data-icon]').attributes('data-icon')).toBe('monitor-02')
  })
})

describe('RecycleBinView bulk entries listing their desktops', () => {
  const names = ['ubuntu-01', 'win11-lab', 'kali', 'dev-box']
  const bulkWithNames = (id: string, desktopNames: string[]) => ({
    ...entry(id, 'bulk', null),
    desktops: desktopNames.length,
    desktop_names: desktopNames
  })

  it('names a bulk entry after its desktops, collapsing past two', async () => {
    items.value = { entries: [bulkWithNames('rb-many', names)] }
    const wrapper = await mountView()

    expect(row(wrapper, 'rb-many').find('span.font-semibold').text()).toBe(
      `${BULK_NAME_KEY}-more:{"names":"ubuntu-01, win11-lab","count":2}`
    )
  })

  it('shows every desktop in a tooltip when the name is collapsed', async () => {
    items.value = { entries: [bulkWithNames('rb-many', names)] }
    const wrapper = await mountView()

    const tooltip = row(wrapper, 'rb-many').findComponent(TooltipContent)
    expect(tooltip.props('subtitle')).toBe('ubuntu-01, win11-lab, kali, dev-box')
  })

  it('shows no tooltip when every name already fits', async () => {
    items.value = { entries: [bulkWithNames('rb-two', names.slice(0, 2))] }
    const wrapper = await mountView()

    expect(row(wrapper, 'rb-two').find('span.font-semibold').text()).toBe('ubuntu-01, win11-lab')
    expect(row(wrapper, 'rb-two').findComponent(TooltipContent).exists()).toBe(false)
  })

  it('uses the desktop icon for a bulk of a single desktop', async () => {
    items.value = { entries: [bulkWithNames('rb-one', ['ubuntu-01'])] }
    const wrapper = await mountView()

    expect(row(wrapper, 'rb-one').find('[data-icon]').attributes('data-icon')).toBe('monitor-02')
  })

  it('finds a bulk entry by a desktop that is not in the visible name', async () => {
    items.value = { entries: [bulkWithNames('rb-many', names), desktopEntry] }
    const wrapper = await mountView()

    wrapper.findComponent(SearchInput).vm.$emit('update:modelValue', 'dev-box')
    await flushPromises()

    expect(row(wrapper, 'rb-many').exists()).toBe(true)
    expect(row(wrapper, 'rb-desktop').exists()).toBe(false)
  })

  it('hands the desktop names to the restore modal', async () => {
    items.value = { entries: [bulkWithNames('rb-many', names)] }
    const wrapper = await mountView()
    const menu = row(wrapper, 'rb-many').findComponent(DropdownButton).props('menuContent') as {
      onClick: () => void
    }[]

    menu[0].onClick()
    await flushPromises()

    expect(wrapper.findComponent(RestoreModal).props('desktopNames')).toEqual(names)
  })

  it('hands the desktop names to the delete modal', async () => {
    items.value = { entries: [bulkWithNames('rb-many', names)] }
    const wrapper = await mountView()
    const menu = row(wrapper, 'rb-many').findComponent(DropdownButton).props('menuContent') as {
      onClick: () => void
    }[]

    menu[1].onClick()
    await flushPromises()

    expect(wrapper.findComponent(DeleteModal).props('desktopNames')).toEqual(names)
  })
})

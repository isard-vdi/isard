import { describe, expect, it, vi } from 'vitest'
import { shallowMount } from '@vue/test-utils'
import { ref } from 'vue'

import DeleteModal from './DeleteModal.vue'
import { AlertModal } from '@/components/modal'

vi.mock('@tanstack/vue-query', () => ({
  useMutation: () => ({ mutate: vi.fn(), isPending: ref(false) }),
  useQueryClient: () => ({ invalidateQueries: vi.fn() })
}))

vi.mock('@/gen/oas/apiv4/@tanstack/vue-query.gen', () => ({
  deleteRecycleBinEntryMutation: () => ({}),
  getRecycleBinItemCountUserQueryKey: () => ['items']
}))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (k: string, p?: object) => (p ? `${k}:${JSON.stringify(p)}` : k) }),
  createI18n: () => ({ global: { locale: { value: 'en-US' }, t: (k: string) => k } })
}))

const mountModal = (props: object) =>
  shallowMount(DeleteModal, {
    props: { open: true, recycleBinId: 'rb-1', ...props },
    global: { renderStubDefaultSlot: true, stubs: { AlertModal: false } }
  })

const modal = (wrapper: ReturnType<typeof mountModal>) => wrapper.findComponent(AlertModal)

describe('DeleteModal', () => {
  it('keeps the usual title for a regular entry', () => {
    const wrapper = mountModal({ itemName: 'my-desktop' })

    expect(modal(wrapper).props('title')).toBe(
      'components.recycle-bin.permanent-delete-modal.title:{"name":"my-desktop"}'
    )
    expect(wrapper.find('[data-testid="desktops-list"]').exists()).toBe(false)
  })

  it('keeps the usual title when a bulk holds a single desktop', () => {
    const wrapper = mountModal({ itemName: 'ubuntu-01', desktopNames: ['ubuntu-01'] })

    expect(modal(wrapper).props('title')).toContain('permanent-delete-modal.title:')
    expect(wrapper.find('[data-testid="desktops-list"]').exists()).toBe(false)
  })

  it('counts the desktops in the title and lists them all for a bulk of several', () => {
    const names = ['ubuntu-01', 'win11-lab', 'kali']
    const wrapper = mountModal({ itemName: 'ubuntu-01, win11-lab and 1 more', desktopNames: names })

    expect(modal(wrapper).props('title')).toBe(
      'components.recycle-bin.permanent-delete-modal.title-desktops:{"count":3}'
    )
    const items = wrapper.findAll('[data-testid="desktops-list"] li').map((li) => li.text())
    expect(items).toEqual(names)
  })
})

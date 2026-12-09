import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { ref } from 'vue'

const desktopsData = ref<unknown>(undefined)
const desktopsPending = ref(false)
const desktopsError = ref(false)
const mutateMock = vi.fn()

vi.mock('@tanstack/vue-query', () => ({
  useQuery: () => ({ data: desktopsData, isPending: desktopsPending, isError: desktopsError }),
  useMutation: (opts: Record<string, unknown>) => ({
    mutate: (vars: Record<string, unknown>) => mutateMock(vars, opts),
    isPending: ref(false)
  }),
  useQueryClient: () => ({ invalidateQueries: vi.fn() })
}))

vi.mock('@/gen/oas/apiv4/@tanstack/vue-query.gen', () => ({
  getMediaDesktopsOptions: (o: { path: { media_id: string } }) => ({
    queryKey: [{ _id: 'getMediaDesktops', ...o.path }]
  }),
  deleteMediaMutation: () => ({})
}))

vi.mock('vue-i18n', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-i18n')>()
  return {
    ...actual,
    useI18n: () => ({ t: (k: string) => k, te: () => false, locale: ref('en-US') })
  }
})

vi.mock('@/components/modal', () => ({
  Modal: {
    name: 'Modal',
    props: ['open', 'title', 'size', 'level'],
    emits: ['close'],
    template: `<div class="modal" :data-open="open"><slot /><slot name="footer" /></div>`
  }
}))

const realDataTable = vi.hoisted(() => ({ on: false }))

vi.mock('@/components/data-table', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/components/data-table')>()
  const { defineComponent, h } = await import('vue')
  const Stub = {
    props: ['headers', 'rows', 'loading'],
    // Paint the #cell-kind slot with the row so a test can read each row's label.
    template: `<table class="data-table"><tr v-for="r in rows" :key="r.id" :data-row-id="r.id"><td>{{ r.name }}</td><td class="kind-cell"><slot name="cell-kind" :row="r">{{ r.kind }}</slot></td><td>{{ r.user_name }}</td></tr></table>`
  }
  return {
    DataTable: defineComponent({
      name: 'DataTable',
      inheritAttrs: false,
      props: {
        headers: { type: Array, default: () => [] },
        rows: { type: Array, default: () => [] },
        loading: Boolean
      },
      setup(props, { attrs, slots }) {
        return () => h(realDataTable.on ? actual.DataTable : Stub, { ...attrs, ...props }, slots)
      }
    })
  }
})

vi.mock('@/components/ui/alert', () => ({
  Alert: {
    props: ['variant'],
    template: `<div class="alert" :data-variant="variant"><slot /></div>`
  },
  AlertTitle: { template: '<div><slot /></div>' },
  AlertDescription: { template: '<div><slot /></div>' }
}))

vi.mock('@/components/ui/button', () => ({
  Button: {
    props: ['disabled', 'hierarchy'],
    emits: ['click'],
    template: `<button :data-h="hierarchy" :disabled="disabled || undefined" @click="$emit('click')"><slot /></button>`
  }
}))

vi.mock('@/components/icon', () => ({ Icon: { template: '<i />' } }))
vi.mock('@/components/icon/featured-outline', () => ({
  FeaturedIconOutline: { template: '<i />' }
}))

import MediaDeleteModal from './MediaDeleteModal.vue'

const DESKTOPS = [
  {
    id: 'd1',
    name: 'Desktop One',
    kind: 'desktop',
    status: 'Started',
    user: 'u1',
    user_name: 'alice'
  },
  {
    id: 'd2',
    name: 'Desktop Two',
    kind: 'desktop',
    status: 'Stopped',
    user: 'u2',
    user_name: 'bob'
  }
]

const mountModal = () =>
  mount(MediaDeleteModal, {
    props: { open: true, mediaId: 'media-1', mediaName: 'disk.iso' },
    global: { mocks: { $t: (k: string) => k } }
  })

const dataTable = (wrapper: ReturnType<typeof mountModal>) =>
  wrapper.findComponent({ name: 'DataTable' })

const confirmButton = (wrapper: ReturnType<typeof mountModal>) => {
  const button = wrapper.findAll('button').find((b) => b.attributes('data-h') === 'destructive')
  if (!button) throw new Error('destructive confirm button not found')
  return button
}

describe('MediaDeleteModal', () => {
  beforeEach(() => {
    desktopsData.value = undefined
    desktopsPending.value = false
    desktopsError.value = false
    realDataTable.on = false
    mutateMock.mockReset()
  })

  it('sorts the user column by the user name, not by the user id', async () => {
    realDataTable.on = true
    desktopsData.value = [
      {
        id: 'd1',
        name: 'Desk A',
        kind: 'desktop',
        status: 'Stopped',
        user: 'u1',
        user_name: 'zoe'
      },
      {
        id: 'd2',
        name: 'Desk B',
        kind: 'desktop',
        status: 'Stopped',
        user: 'u2',
        user_name: 'adam'
      }
    ]
    const wrapper = mountModal()

    const sortButtons = wrapper.findAll('button[aria-label="common.actions.sort"]')
    expect(sortButtons).toHaveLength(3)
    const userSort = sortButtons[2]
    if (!userSort) throw new Error('user column sort button not found')

    await userSort.trigger('click')
    let text = wrapper.text()
    expect(text.indexOf('Desk B')).toBeLessThan(text.indexOf('Desk A'))

    await userSort.trigger('click')
    text = wrapper.text()
    expect(text.indexOf('Desk A')).toBeLessThan(text.indexOf('Desk B'))
    const avatars = wrapper.findAllComponents({ name: 'AvatarLabel' })
    expect(avatars.map((a) => a.props('name'))).toEqual(['zoe', 'adam'])
  })

  it('lists the desktops that use the media and warns they will be stopped', () => {
    desktopsData.value = DESKTOPS
    const wrapper = mountModal()

    const table = dataTable(wrapper)
    expect(table.exists()).toBe(true)

    const rows = table.props('rows') as Record<string, unknown>[]
    expect(rows).toHaveLength(2)
    expect(rows[0]).toMatchObject(DESKTOPS[0])
    expect(rows[1]).toMatchObject(DESKTOPS[1])

    const headers = table.props('headers') as { key: string; name: string }[]
    expect(headers.map((h) => [h.key, h.name])).toEqual([
      ['kind', 'components.media.delete-modal.headers.kind'],
      ['name', 'components.media.delete-modal.headers.name'],
      ['user_name', 'components.media.delete-modal.headers.user']
    ])

    expect(wrapper.text()).toContain('components.media.delete-modal.warning')
    expect(wrapper.text()).toContain('Desktop One')
    expect(wrapper.text()).toContain('Desktop Two')
  })

  it('labels a template that uses the media as a template', () => {
    desktopsData.value = [
      {
        id: 'tpl-1',
        name: 'A Template',
        kind: 'template',
        status: 'Stopped',
        user: 'u1',
        user_name: 'alice'
      },
      {
        id: 'desk-1',
        name: 'A Desktop',
        kind: 'desktop',
        status: 'Started',
        user: 'u2',
        user_name: 'bob'
      }
    ]
    const wrapper = mountModal()

    const templateKind = wrapper.find('[data-row-id="tpl-1"] .kind-cell').text()
    const desktopKind = wrapper.find('[data-row-id="desk-1"] .kind-cell').text()

    expect(desktopKind).toContain('domains.desktops')
    expect(templateKind).toContain('domains.templates')
    expect(templateKind).not.toBe(desktopKind)
  })

  it('asks a plain confirmation when nothing uses the media', () => {
    desktopsData.value = []
    const wrapper = mountModal()

    expect(dataTable(wrapper).exists()).toBe(false)
    expect(wrapper.text()).toContain('components.media.delete-modal.empty')
    expect(wrapper.text()).not.toContain('components.media.delete-modal.warning')
  })

  it('keeps the delete button disabled while the list loads', () => {
    desktopsPending.value = true
    const wrapper = mountModal()

    expect(confirmButton(wrapper).attributes('disabled')).toBeDefined()
  })

  it('does not allow deleting when the list cannot be loaded', () => {
    desktopsError.value = true
    const wrapper = mountModal()

    expect(wrapper.text()).toContain('components.media.delete-modal.load-error')
    expect(confirmButton(wrapper).attributes('disabled')).toBeDefined()
    expect(mutateMock).not.toHaveBeenCalled()
  })

  it('deletes and emits deleted on confirm', async () => {
    desktopsData.value = []
    const wrapper = mountModal()

    await confirmButton(wrapper).trigger('click')

    expect(mutateMock).toHaveBeenCalledTimes(1)
    const [vars, opts] = mutateMock.mock.calls[0] as [
      Record<string, unknown>,
      { onSuccess?: () => void }
    ]
    expect(vars).toEqual({ path: { media_id: 'media-1' } })

    opts.onSuccess?.()
    expect(wrapper.emitted('deleted')).toBeTruthy()
  })
})

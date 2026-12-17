import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

import { i18n } from '@/lib/i18n'

// DataTable has its own spec; stub it so the test reads the rows the wrapper passes.
vi.mock('@/components/data-table', () => ({
  DataTable: {
    props: ['headers', 'rows', 'pageSize', 'isClickable', 'loading', 'cellClass'],
    template:
      '<div data-test="dt"><div v-for="(r, i) in rows" :key="i" data-test="dt-row">{{ r.kind }}|{{ r.name }}|{{ r.user }}</div></div>'
  }
}))

import TemplateDependenciesTable from './TemplateDependenciesTable.vue'

const global = { plugins: [i18n] }
const bodyRows = (w: ReturnType<typeof mount>) => w.findAll('[data-test="dt-row"]')

describe('TemplateDependenciesTable', () => {
  it('renders kind, name and user for each owned item', () => {
    const items = [
      { id: 'd1', kind: 'desktop', name: 'Alpha workstation', user: 'alice' },
      { id: 't1', kind: 'template', name: 'Beta golden image', user: 'bob' }
    ]

    const wrapper = mount(TemplateDependenciesTable, { props: { items }, global })

    expect(bodyRows(wrapper)).toHaveLength(2)
    const text = wrapper.text()
    expect(text).toContain('Alpha workstation')
    expect(text).toContain('Beta golden image')
    expect(text).toContain('alice')
    expect(text).toContain('bob')
    expect(text).toContain('desktop')
    expect(text).toContain('template')
  })

  it('counts redacted items instead of rendering empty rows', () => {
    const items = [
      { id: 'd1', kind: 'desktop', name: 'Alpha workstation', user: 'alice' },
      {},
      {},
      {}
    ]

    const wrapper = mount(TemplateDependenciesTable, { props: { items }, global })

    // Only the owned item becomes a table row; the three empty objects do not.
    expect(bodyRows(wrapper)).toHaveLength(1)
    expect(wrapper.text()).toContain('Alpha workstation')

    // The redacted items are surfaced as a count, never as blank "*****" rows.
    expect(wrapper.text()).not.toContain('*****')
    expect(wrapper.text()).toContain('3')
  })
})

describe('TemplateDependenciesTable with only items of other users', () => {
  it('renders no table, only a message counting them', () => {
    const wrapper = mount(TemplateDependenciesTable, { props: { items: [{}, {}, {}] }, global })

    expect(wrapper.find('[data-test="dt"]').exists()).toBe(false)
    expect(wrapper.text()).toContain(
      i18n.global.t('components.templates.dependencies-table.not-yours', { count: 3 }, 3)
    )
  })
})

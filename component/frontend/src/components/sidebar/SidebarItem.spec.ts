import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { SidebarProvider } from '@/components/ui/sidebar'
import SidebarItem from './SidebarItem.vue'

const subItems = [
  { key: 'summary', label: 'Summary', icon: 'calendar-check-01', href: '/a', selected: false },
  { key: 'planning', label: 'Planning', icon: 'calendar-plus-02', href: '/b', selected: false }
]

const render = () =>
  mount(
    {
      components: { SidebarProvider, SidebarItem },
      template: `<SidebarProvider><SidebarItem icon="calendar-date" label="Bookings" collapsed :sub-items="subItems" /></SidebarProvider>`,
      setup: () => ({ subItems })
    },
    { attachTo: document.body, global: { stubs: { RouterLink: true } } }
  )

const trigger = () => document.querySelector('[data-sidebar="menu-button"]') as HTMLElement
const menu = () => document.querySelector('[role="menu"]')
const pointer = (el: Element, type: string, pointerType = 'mouse') => {
  const event = new MouseEvent(type, { bubbles: true })
  Object.defineProperty(event, 'pointerType', { value: pointerType })
  el.dispatchEvent(event)
}

describe('SidebarItem collapsed with sub-items', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => {
    vi.useRealTimers()
    document.body.innerHTML = ''
  })

  it('opens the sub-items on hover and closes them after leaving', async () => {
    const wrapper = render()
    pointer(trigger(), 'pointerenter')
    await vi.advanceTimersByTimeAsync(0)
    expect(menu()?.textContent).toContain('Planning')

    pointer(trigger(), 'pointerleave')
    await vi.advanceTimersByTimeAsync(300)
    expect(menu()).toBeNull()
    wrapper.unmount()
  })

  it('stays open while the pointer moves from the icon to the menu', async () => {
    const wrapper = render()
    pointer(trigger(), 'pointerenter')
    await vi.advanceTimersByTimeAsync(0)
    pointer(trigger(), 'pointerleave')
    await vi.advanceTimersByTimeAsync(50)
    pointer(menu()!, 'pointerenter')
    await vi.advanceTimersByTimeAsync(300)
    expect(menu()).not.toBeNull()
    wrapper.unmount()
  })

  it('ignores touch pointers', async () => {
    const wrapper = render()
    pointer(trigger(), 'pointerenter', 'touch')
    await vi.advanceTimersByTimeAsync(0)
    expect(menu()).toBeNull()
    wrapper.unmount()
  })
})

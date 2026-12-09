import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import ViewerProgressFill from './ViewerProgressFill.vue'
import { viewerIsFlagged, viewerIsLocked, viewerIsWaiting, type Viewer } from '.'

const bar = '[data-testid="viewer-fill-bar"]'
const track = '[data-testid="viewer-fill-track"]'

const viewer = (extra: Partial<Viewer> = {}): Viewer => ({
  id: 'browser-rdp',
  loading: true,
  ...extra
})

describe('ViewerProgressFill', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('draws the step of a running check', () => {
    const wrapper = mount(ViewerProgressFill, { props: { viewer: viewer({ progress: 50 }) } })
    expect(wrapper.find(bar).attributes('style')).toContain('width: 50%')
  })

  it('draws nothing on a plain active viewer', () => {
    const wrapper = mount(ViewerProgressFill, { props: { viewer: viewer({ loading: false }) } })
    expect(wrapper.find(track).exists()).toBe(false)
  })

  it('runs to the end when the check finishes, then goes away', async () => {
    const wrapper = mount(ViewerProgressFill, { props: { viewer: viewer({ progress: 80 }) } })
    await wrapper.setProps({ viewer: viewer({ loading: false }) })
    expect(wrapper.find(bar).attributes('style')).toContain('width: 100%')
    vi.runAllTimers()
    await nextTick()
    expect(wrapper.find(track).exists()).toBe(false)
  })

  it.each(['button', 'menu'] as const)('drops the bar at once on a %s error', async (surface) => {
    const wrapper = mount(ViewerProgressFill, {
      props: { viewer: viewer({ progress: 50 }), surface }
    })
    await wrapper.setProps({ viewer: viewer({ tone: 'error' }) })
    expect(wrapper.find('span').exists()).toBe(false)
  })

  it.each(['button', 'menu'] as const)('draws nothing on a %s error from the start', (surface) => {
    const wrapper = mount(ViewerProgressFill, {
      props: { viewer: viewer({ loading: false, tone: 'error' }), surface }
    })
    expect(wrapper.find('span').exists()).toBe(false)
  })

  it('is hidden from assistive tech: the button carries the step', () => {
    const wrapper = mount(ViewerProgressFill, { props: { viewer: viewer({ progress: 10 }) } })
    expect(wrapper.find(track).attributes('aria-hidden')).toBe('true')
    expect(wrapper.find('[role="progressbar"]').exists()).toBe(false)
  })

  it('tells the host when the viewer is drawn as inactive', () => {
    expect(viewerIsLocked(viewer({ progress: 10 }))).toBe(true)
    expect(viewerIsLocked(viewer({ progress: 10, loading: false }))).toBe(false)
    expect(viewerIsLocked(viewer({ tone: 'error' }))).toBe(false)
    expect(viewerIsLocked(viewer({ tone: 'info', status: 'shutting down' }))).toBe(true)
  })

  it('spins only while waiting for something that will happen on its own', () => {
    expect(viewerIsWaiting(viewer({ tone: 'wait', progress: 50 }))).toBe(true)
    expect(viewerIsWaiting(viewer())).toBe(true)
    expect(viewerIsWaiting(viewer({ tone: 'info', status: 'shutting down' }))).toBe(false)
    expect(viewerIsWaiting(viewer({ tone: 'error' }))).toBe(false)
    expect(viewerIsWaiting(viewer({ tone: 'wait', loading: false }))).toBe(false)
  })

  it('drops the bar at once when the desktop starts shutting down mid-check', async () => {
    const wrapper = mount(ViewerProgressFill, { props: { viewer: viewer({ progress: 50 }) } })
    await wrapper.setProps({ viewer: viewer({ tone: 'info', status: 'shutting down' }) })
    expect(wrapper.find(track).exists()).toBe(false)
  })

  it('flags only a caveat and an error, not a running check', () => {
    expect(viewerIsFlagged(viewer({ tone: 'warn', loading: false }))).toBe(true)
    expect(viewerIsFlagged(viewer({ tone: 'error' }))).toBe(true)
    expect(viewerIsFlagged(viewer({ tone: 'wait', progress: 50 }))).toBe(false)
    expect(viewerIsFlagged(viewer({ loading: false }))).toBe(false)
  })

  it('uses a light bar on a blue button that can be pressed during the check', () => {
    const open = viewer({ progress: 50, loading: false })
    const wrapper = mount(ViewerProgressFill, { props: { viewer: open } })
    expect(wrapper.find(bar).classes()).toContain('bg-[var(--brand-500)]')
    expect(wrapper.find(track).classes()).toContain('bg-brand-900')
  })

  it('uses the brand bar on an inactive button and on the dropdown', () => {
    const locked = mount(ViewerProgressFill, { props: { viewer: viewer({ progress: 50 }) } })
    expect(locked.find(bar).classes()).toContain('bg-brand-700')
    const menu = mount(ViewerProgressFill, {
      props: { viewer: viewer({ progress: 50, loading: false }), surface: 'menu' }
    })
    expect(menu.find(bar).classes()).toContain('bg-brand-700')
  })

  it('keeps the bar colours while it runs to the end', async () => {
    const wrapper = mount(ViewerProgressFill, { props: { viewer: viewer({ progress: 80 }) } })
    await wrapper.setProps({ viewer: viewer({ loading: false }) })
    expect(wrapper.find(bar).classes()).toContain('bg-brand-700')
  })
})

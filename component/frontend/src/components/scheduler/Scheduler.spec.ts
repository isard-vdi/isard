import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, h, nextTick } from 'vue'
import SchedulerWeekView from './SchedulerWeekView.vue'
import Scheduler from './Scheduler.vue'
import { injectSchedulerContext } from './context'
import type { SchedulerEvent as TSchedulerEvent } from './types'
import { i18n } from '@/lib/i18n'

const sampleEvents: TSchedulerEvent[] = [
  {
    id: 'e1',
    start: new Date(2026, 5, 8, 9, 0),
    end: new Date(2026, 5, 8, 10, 30),
    title: 'Standup',
    variant: 'default'
  },
  {
    id: 'e2',
    start: new Date(2026, 5, 9, 14, 0),
    end: new Date(2026, 5, 9, 15, 0),
    title: 'Review',
    variant: 'success'
  }
]

/**
 * Helper that mounts <Scheduler> with a child that injects the context
 * and exposes it on `wrapper.vm`. Lets us assert on context values.
 */
function mountWithContextProbe(props: Record<string, unknown>) {
  let captured: ReturnType<typeof injectSchedulerContext> | null = null
  const Probe = defineComponent({
    setup() {
      captured = injectSchedulerContext()
      return () => h('div')
    }
  })
  const wrapper = mount(Scheduler, {
    props,
    slots: { default: () => h(Probe) }
  })
  return { wrapper, ctx: () => captured! }
}

describe('Scheduler — root', () => {
  it('provides context with default view "week" when no defaultView given', () => {
    const { ctx } = mountWithContextProbe({ events: sampleEvents })
    expect(ctx().view.value).toBe('week')
  })

  it('respects defaultView prop', () => {
    const { ctx } = mountWithContextProbe({ events: sampleEvents, defaultView: 'day' })
    expect(ctx().view.value).toBe('day')
  })

  it('respects defaultAnchor prop', () => {
    const anchor = new Date(2026, 0, 15)
    const { ctx } = mountWithContextProbe({ events: sampleEvents, defaultAnchor: anchor })
    expect(ctx().anchor.value.getTime()).toBe(anchor.getTime())
  })

  it('filters events by visible range', () => {
    const { ctx } = mountWithContextProbe({
      events: sampleEvents,
      defaultView: 'week',
      defaultAnchor: new Date(2026, 5, 10) // week of June 8-14
    })
    expect(ctx().events.value).toHaveLength(2)
  })

  it('excludes events outside the visible range', () => {
    const { ctx } = mountWithContextProbe({
      events: sampleEvents,
      defaultView: 'day',
      defaultAnchor: new Date(2026, 5, 8) // only June 8
    })
    expect(ctx().events.value).toHaveLength(1)
    expect(ctx().events.value[0].id).toBe('e1')
  })

  it('goNext on week view advances anchor by 7 days', () => {
    const { ctx } = mountWithContextProbe({
      events: [],
      defaultAnchor: new Date(2026, 5, 8)
    })
    const before = ctx().anchor.value.getDate()
    ctx().goNext()
    expect(ctx().anchor.value.getDate()).toBe(before + 7)
  })

  it('goPrev on month view subtracts one month', () => {
    const { ctx } = mountWithContextProbe({
      events: [],
      defaultView: 'month',
      defaultAnchor: new Date(2026, 5, 15)
    })
    ctx().goPrev()
    expect(ctx().anchor.value.getMonth()).toBe(4) // May
  })

  it('goToday sets anchor to today', () => {
    const { ctx } = mountWithContextProbe({
      events: [],
      defaultAnchor: new Date(2026, 0, 1)
    })
    ctx().goToday()
    const now = new Date()
    expect(ctx().anchor.value.getFullYear()).toBe(now.getFullYear())
    expect(ctx().anchor.value.getMonth()).toBe(now.getMonth())
    expect(ctx().anchor.value.getDate()).toBe(now.getDate())
  })

  it('emits update:view when setView is called', async () => {
    const { wrapper, ctx } = mountWithContextProbe({ events: [] })
    ctx().setView('day')
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('update:view')).toBeTruthy()
    expect(wrapper.emitted('update:view')![0]).toEqual(['day'])
  })

  it('emits update:anchor when setAnchor is called', async () => {
    const { wrapper, ctx } = mountWithContextProbe({ events: [] })
    const newAnchor = new Date(2026, 11, 25)
    ctx().setAnchor(newAnchor)
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('update:anchor')).toBeTruthy()
  })

  it('respects controlled view via v-model:view (prop wins over internal state)', async () => {
    const { wrapper, ctx } = mountWithContextProbe({ events: [], view: 'day' })
    expect(ctx().view.value).toBe('day')
    await wrapper.setProps({ view: 'month' })
    expect(ctx().view.value).toBe('month')
  })

  it('readonly prop is exposed via context', () => {
    const { ctx } = mountWithContextProbe({ events: [], readonly: true })
    expect(ctx().readonly.value).toBe(true)
  })

  it('disabledSplitIds is exposed as a Set', () => {
    const { ctx } = mountWithContextProbe({
      events: [],
      disabledSplitIds: ['availability']
    })
    expect(ctx().disabledSplitIds.value.has('availability')).toBe(true)
  })

  it('hourRange defaults to [0, 24]', () => {
    const { ctx } = mountWithContextProbe({ events: [] })
    expect(ctx().hourRange.value).toEqual([0, 24])
  })

  it('snapToMinutes defaults to 15', () => {
    const { ctx } = mountWithContextProbe({ events: [] })
    expect(ctx().snapToMinutes.value).toBe(15)
  })

  it('headingValue updates when locale prop changes', async () => {
    const { wrapper, ctx } = mountWithContextProbe({
      events: [],
      defaultView: 'month',
      defaultAnchor: new Date(2026, 5, 15),
      locale: 'en'
    })
    const before = ctx().headingValue.value
    await wrapper.setProps({ locale: 'ca' })
    expect(ctx().headingValue.value).not.toBe(before)
  })
})

import SchedulerPrevButton from './SchedulerPrevButton.vue'
import SchedulerNextButton from './SchedulerNextButton.vue'
import SchedulerTodayButton from './SchedulerTodayButton.vue'

function mountToolbarButton(button: any, schedulerProps: Record<string, unknown>) {
  return mount(Scheduler, {
    props: schedulerProps,
    slots: { default: () => h(button) }
  })
}

describe('SchedulerPrevButton', () => {
  it('clicking it advances the anchor backwards', async () => {
    const w = mountToolbarButton(SchedulerPrevButton, {
      events: [],
      defaultView: 'week',
      defaultAnchor: new Date(2026, 5, 15)
    })
    await w.find('[data-slot="scheduler-prev-button"]').trigger('click')
    const after = w.emitted('update:anchor')![0][0] as Date
    expect(after.getDate()).toBe(8)
  })

  it('has aria-label for accessibility', () => {
    const w = mountToolbarButton(SchedulerPrevButton, { events: [] })
    expect(w.find('[data-slot="scheduler-prev-button"]').attributes('aria-label')).toBeTruthy()
  })
})

describe('SchedulerNextButton', () => {
  it('clicking advances forward', async () => {
    const w = mountToolbarButton(SchedulerNextButton, {
      events: [],
      defaultView: 'week',
      defaultAnchor: new Date(2026, 5, 8)
    })
    await w.find('[data-slot="scheduler-next-button"]').trigger('click')
    const after = w.emitted('update:anchor')![0][0] as Date
    expect(after.getDate()).toBe(15)
  })
})

describe('SchedulerTodayButton', () => {
  it('clicking sets anchor to today', async () => {
    const w = mountToolbarButton(SchedulerTodayButton, {
      events: [],
      defaultAnchor: new Date(2026, 0, 1)
    })
    await w.find('[data-slot="scheduler-today-button"]').trigger('click')
    const after = w.emitted('update:anchor')![0][0] as Date
    const now = new Date()
    expect(after.getDate()).toBe(now.getDate())
  })
})

import SchedulerHeading from './SchedulerHeading.vue'

describe('SchedulerHeading', () => {
  afterEach(() => {
    document.body.innerHTML = ''
  })

  const mountHeading = (view: 'day' | 'week' | 'month', anchor: Date) =>
    mount(Scheduler, {
      props: { events: [], defaultView: view, defaultAnchor: anchor, locale: 'en-US' },
      slots: { default: () => h(SchedulerHeading) },
      global: { plugins: [i18n] },
      attachTo: document.body
    })

  const combobox = (w: ReturnType<typeof mountHeading>, name: string) =>
    w.find(`[data-slot="scheduler-heading"] [role="combobox"][aria-label="${name}"]`)

  async function pick(w: ReturnType<typeof mountHeading>, name: string, option: string) {
    await combobox(w, name).trigger('keydown', { key: 'Enter' })
    await flushPromises()
    const item = Array.from(document.body.querySelectorAll<HTMLElement>('[role="option"]')).find(
      (el) => el.textContent?.trim() === option
    )
    if (!item) throw new Error(`no "${option}" option in the ${name} list`)
    item.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    await flushPromises()
  }

  const anchorOf = (w: ReturnType<typeof mountHeading>) => {
    const updates = w.emitted('update:anchor') ?? []
    return updates[updates.length - 1]?.[0] as Date | undefined
  }

  it('renders ctx.headingValue for the current view+anchor', () => {
    const w = mountHeading('month', new Date(2026, 5, 15))
    const text = w.find('[data-slot="scheduler-heading"]').text()
    expect(text.toLowerCase()).toMatch(/2026/)
  })

  it('offers the month and the year as dropdowns in the month view', () => {
    const w = mountHeading('month', new Date(2026, 5, 15))
    expect(combobox(w, 'Month').text()).toBe('June')
    expect(combobox(w, 'Year').text()).toBe('2026')
    expect(w.find('[data-slot="scheduler-heading"] h2').text()).toBe('June 2026')
  })

  it.each(['week', 'day'] as const)('keeps a plain heading in the %s view', (view) => {
    const w = mountHeading(view, new Date(2026, 5, 10))
    expect(w.find('[role="combobox"]').exists()).toBe(false)
    expect(w.find('[data-slot="scheduler-heading"]').text()).toContain('2026')
  })

  it('moves to the month picked, staying in the month view', async () => {
    const w = mountHeading('month', new Date(2026, 5, 15))
    await pick(w, 'Month', 'March')
    expect(anchorOf(w)).toEqual(new Date(2026, 2, 15))
    expect(combobox(w, 'Month').text()).toBe('March')
    expect(w.emitted('update:view')).toBeUndefined()
  })

  it('moves to the year picked, on the last day of a shorter month', async () => {
    const w = mountHeading('month', new Date(2028, 1, 29))
    await pick(w, 'Year', '2027')
    expect(anchorOf(w)).toEqual(new Date(2027, 1, 28))
    expect(combobox(w, 'Year').text()).toBe('2027')
  })

  it("lists the anchor's year even far from today", async () => {
    const w = mountHeading('month', new Date(1990, 0, 1))
    await pick(w, 'Year', '1990')
    expect(combobox(w, 'Year').text()).toBe('1990')
  })
})

import { Icon } from '@/components/icon'
import SchedulerViewSwitcher from './SchedulerViewSwitcher.vue'

describe('SchedulerViewSwitcher', () => {
  it('shows all allowed views as toggle items', () => {
    const w = mount(Scheduler, {
      props: { events: [], allowedViews: ['day', 'week'] },
      slots: { default: () => h(SchedulerViewSwitcher) }
    })
    const items = w.findAll('[data-slot="scheduler-view-switcher"] button')
    expect(items).toHaveLength(2)
    expect(w.findAllComponents(Icon).map((icon) => icon.props('name'))).toEqual([
      'calendar-date',
      'columns-03'
    ])
  })

  it('clicking a view changes ctx.view and emits update:view', async () => {
    const w = mount(Scheduler, {
      props: { events: [], defaultView: 'week' },
      slots: { default: () => h(SchedulerViewSwitcher) }
    })
    const dayBtn = w
      .findAll('[data-slot="scheduler-view-switcher"] button')
      .find((b) => b.text().toLowerCase().includes('day'))!
    await dayBtn.trigger('click')
    expect(w.emitted('update:view')![0]).toEqual(['day'])
  })
})

import SchedulerEvent from './SchedulerEvent.vue'
import SchedulerSplitHeader from './SchedulerSplitHeader.vue'
import SchedulerTimeAxis from './SchedulerTimeAxis.vue'
import SchedulerDayView from './SchedulerDayView.vue'

describe('SchedulerEvent', () => {
  const event = {
    id: 'e1',
    start: new Date(2026, 5, 8, 9, 0),
    end: new Date(2026, 5, 8, 10, 30),
    title: 'Meeting'
  }

  it('renders the event title', () => {
    const w = mount(Scheduler, {
      props: { events: [event] },
      slots: { default: () => h(SchedulerEvent, { event }) }
    })
    expect(w.find('[data-slot="scheduler-event"]').text()).toContain('Meeting')
  })

  it.each([
    ['default', 'bg-brand-700'],
    ['success', 'bg-success-800'],
    ['warning', 'bg-warning-700'],
    ['destructive', 'bg-error-600'],
    ['muted', 'bg-gray-warm-200']
  ])('variant %s uses class containing %s', (variant, expected) => {
    const w = mount(Scheduler, {
      props: { events: [{ ...event, variant: variant as any }] },
      slots: { default: () => h(SchedulerEvent, { event: { ...event, variant: variant as any } }) }
    })
    expect(w.find('[data-slot="scheduler-event"]').classes().join(' ')).toContain(expected)
  })

  it('emits eventClick on click via ctx', async () => {
    const w = mount(Scheduler, {
      props: { events: [event] },
      slots: { default: () => h(SchedulerEvent, { event }) }
    })
    await w.find('[data-slot="scheduler-event"]').trigger('click')
    const emitted = w.emitted('eventClick')
    expect(emitted).toBeTruthy()
    expect((emitted![0][0] as any).event.id).toBe('e1')
  })

  it('has role=button and tabindex=0 for keyboard a11y', () => {
    const w = mount(Scheduler, {
      props: { events: [event] },
      slots: { default: () => h(SchedulerEvent, { event }) }
    })
    const el = w.find('[data-slot="scheduler-event"]')
    expect(el.attributes('role')).toBe('button')
    expect(el.attributes('tabindex')).toBe('0')
  })

  it('Enter triggers eventClick', async () => {
    const w = mount(Scheduler, {
      props: { events: [event] },
      slots: { default: () => h(SchedulerEvent, { event }) }
    })
    await w.find('[data-slot="scheduler-event"]').trigger('keydown', { key: 'Enter' })
    expect(w.emitted('eventClick')).toBeTruthy()
  })

  describe('context menu', () => {
    const openMenu = async (shown: TSchedulerEvent) => {
      const w = mount(Scheduler, {
        props: { events: [shown] },
        slots: { default: () => h(SchedulerEvent, { event: shown }) },
        attachTo: document.body
      })
      const menuEvent = new MouseEvent('contextmenu', { bubbles: true, cancelable: true })
      w.find('[data-slot="scheduler-event"]').element.dispatchEvent(menuEvent)
      await flushPromises()
      const items = Array.from(document.querySelectorAll<HTMLElement>('[role="menuitem"]'))
      return { w, items, browserMenu: !menuEvent.defaultPrevented }
    }

    it('opens the entries of the event on a right click, and runs the one chosen', async () => {
      const onSelect = vi.fn()
      const { w, items, browserMenu } = await openMenu({
        ...event,
        menu: [{ label: 'Copy ID', onSelect }]
      })

      expect(browserMenu).toBe(false)
      expect(items.map((item) => item.textContent?.trim())).toEqual(['Copy ID'])
      items[0].click()
      expect(onSelect).toHaveBeenCalledOnce()
      w.unmount()
    })

    // The menu's trigger forces pointer-events: auto, which would let a background card catch the
    // drags meant for its slot, and every card the clicks meant to close an open menu.
    it.each([
      ['with entries', { ...event, menu: [{ label: 'Copy ID', onSelect: vi.fn() }] }],
      ['in the background', { ...event, background: true }]
    ])('leaves the pointer events of a card %s to its class', (_, shown) => {
      const w = mount(Scheduler, {
        props: { events: [shown] },
        slots: { default: () => h(SchedulerEvent, { event: shown }) }
      })

      const card = w.find('[data-slot="scheduler-event"]').element as HTMLElement
      expect(card.style.pointerEvents).toBe('')
    })

    it('keeps the pointer off every card while a menu is open, the background ones too', async () => {
      const withMenu = { ...event, menu: [{ label: 'Copy ID', onSelect: vi.fn() }] }
      const background = { ...event, id: 'bg', background: true, class: 'pointer-events-auto' }
      const w = mount(Scheduler, {
        props: { events: [withMenu, background] },
        slots: {
          default: () => [
            h(SchedulerEvent, { event: withMenu }),
            h(SchedulerEvent, { event: background })
          ]
        },
        attachTo: document.body
      })
      const cards = () =>
        w
          .findAll('[data-slot="scheduler-event"]')
          .map((card) => (card.element as HTMLElement).style.pointerEvents)

      await w.find('[data-slot="scheduler-event"]').trigger('contextmenu')
      await flushPromises()
      expect(cards()).toEqual(['none', 'none'])

      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
      await flushPromises()
      expect(document.querySelector('[data-slot="scheduler-event-menu"]')).toBeNull()
      expect(cards()).toEqual(['', ''])
      w.unmount()
    })

    it.each([
      ['without entries', { ...event }],
      [
        'in the background',
        { ...event, background: true, menu: [{ label: 'Copy ID', onSelect: vi.fn() }] }
      ]
    ])('leaves the browser menu to an event %s', async (_, shown) => {
      const { w, items, browserMenu } = await openMenu(shown)

      expect(items).toHaveLength(0)
      expect(browserMenu).toBe(true)
      w.unmount()
    })
  })
})

describe('SchedulerSplitHeader', () => {
  it('renders the split label', () => {
    const w = mount(Scheduler, {
      props: { events: [] },
      slots: {
        default: () => h(SchedulerSplitHeader, { split: { id: 's1', label: 'Bookings' } })
      }
    })
    expect(w.find('[data-slot="scheduler-split-header"]').text()).toContain('Bookings')
  })
})

describe('SchedulerTimeAxis', () => {
  it('renders one cell per hour in the hour range', () => {
    const w = mount(Scheduler, {
      props: { events: [], hourRange: [9, 12] },
      slots: { default: () => h(SchedulerTimeAxis) }
    })
    const cells = w.findAll('[data-slot="scheduler-time-axis-cell"]')
    expect(cells).toHaveLength(3)
  })
})

describe('SchedulerDayView (render)', () => {
  it('renders a column per split (or one column if no splits)', () => {
    const w = mount(Scheduler, {
      props: {
        events: [],
        defaultView: 'day',
        splits: [
          { id: 'a', label: 'A' },
          { id: 'b', label: 'B' }
        ]
      },
      slots: { default: () => h(SchedulerDayView) }
    })
    expect(w.findAll('[data-slot="scheduler-day-column"]')).toHaveLength(2)
  })

  it('places events inside their split column', () => {
    const w = mount(Scheduler, {
      props: {
        events: [
          {
            id: 'e1',
            start: new Date(2026, 5, 8, 9, 0),
            end: new Date(2026, 5, 8, 10, 0),
            title: 'A-evt',
            splitId: 'a'
          }
        ],
        defaultView: 'day',
        defaultAnchor: new Date(2026, 5, 8),
        splits: [
          { id: 'a', label: 'A' },
          { id: 'b', label: 'B' }
        ]
      },
      slots: { default: () => h(SchedulerDayView) }
    })
    const columnA = w.find('[data-slot="scheduler-day-column"][data-split-id="a"]')
    expect(columnA.text()).toContain('A-evt')
  })

  it('cell click emits cellClick', async () => {
    const w = mount(Scheduler, {
      props: {
        events: [],
        defaultView: 'day',
        defaultAnchor: new Date(2026, 5, 8)
      },
      slots: { default: () => h(SchedulerDayView) }
    })
    const cell = w.find('[data-slot="scheduler-day-cell"]')
    await cell.trigger('click')
    expect(w.emitted('cellClick')).toBeTruthy()
  })
})

describe('SchedulerWeekView (render)', () => {
  it('renders 7 day columns', () => {
    const w = mount(Scheduler, {
      props: {
        events: [],
        defaultView: 'week',
        defaultAnchor: new Date(2026, 5, 10)
      },
      slots: { default: () => h(SchedulerWeekView) }
    })
    expect(w.findAll('[data-slot="scheduler-week-day"]')).toHaveLength(7)
  })

  it('places event in the day column matching its start date', () => {
    const w = mount(Scheduler, {
      props: {
        events: [
          {
            id: 'e1',
            start: new Date(2026, 5, 10, 9, 0),
            end: new Date(2026, 5, 10, 10, 0),
            title: 'Wed-evt'
          }
        ],
        defaultView: 'week',
        defaultAnchor: new Date(2026, 5, 10)
      },
      slots: { default: () => h(SchedulerWeekView) }
    })
    // June 10 is Wednesday — index 2 (Mon=0, Tue=1, Wed=2)
    const wedCol = w.findAll('[data-slot="scheduler-week-day"]')[2]
    expect(wedCol.text()).toContain('Wed-evt')
  })
})

import SchedulerMonthView from './SchedulerMonthView.vue'

describe('SchedulerMonthView', () => {
  it('renders 6 rows × 7 columns = 42 day cells', () => {
    const w = mount(Scheduler, {
      props: {
        events: [],
        defaultView: 'month',
        defaultAnchor: new Date(2026, 5, 15)
      },
      slots: { default: () => h(SchedulerMonthView) }
    })
    expect(w.findAll('[data-slot="scheduler-month-day"]')).toHaveLength(42)
  })

  it('shows "+N more" when a day has more than 3 events', () => {
    const events = Array.from({ length: 5 }, (_, i) => ({
      id: `e${i}`,
      start: new Date(2026, 5, 10, 9 + i, 0),
      end: new Date(2026, 5, 10, 10 + i, 0),
      title: `Evt ${i}`
    }))
    const w = mount(Scheduler, {
      props: {
        events,
        defaultView: 'month',
        defaultAnchor: new Date(2026, 5, 10)
      },
      slots: { default: () => h(SchedulerMonthView) }
    })
    expect(w.text()).toContain('+2 more')
  })

  it('cell click emits cellClick with that day', async () => {
    const w = mount(Scheduler, {
      props: {
        events: [],
        defaultView: 'month',
        defaultAnchor: new Date(2026, 5, 15)
      },
      slots: { default: () => h(SchedulerMonthView) }
    })
    await w.findAll('[data-slot="scheduler-month-day"]')[15].trigger('click')
    expect(w.emitted('cellClick')).toBeTruthy()
  })

  it.each([
    ['readonly', true, false],
    ['disabled', false, true]
  ])('a %s day looks and acts as not clickable', async (_, readonly, disabled) => {
    const w = mount(Scheduler, {
      props: {
        events: [],
        readonly,
        defaultView: 'month',
        defaultAnchor: new Date(2026, 5, 15)
      },
      slots: { default: () => h(SchedulerMonthView, { isDayDisabled: () => disabled }) }
    })
    const day = w.findAll('[data-slot="scheduler-month-day"]')[15]
    expect(day.classes()).not.toContain('cursor-pointer')
    expect(day.find('button').attributes('disabled')).toBeDefined()
    await day.trigger('click')
    expect(w.emitted('cellClick')).toBeFalsy()
  })
})

describe('SchedulerMonthView days', () => {
  it('shows the events of its last week, beyond the month', () => {
    const w = mount(Scheduler, {
      props: {
        events: [
          {
            id: 'late',
            title: 'Late',
            start: new Date(2026, 6, 10, 9),
            end: new Date(2026, 6, 10, 10)
          }
        ],
        defaultView: 'month',
        defaultAnchor: new Date(2026, 5, 15)
      },
      slots: { default: () => h(SchedulerMonthView) }
    })
    expect(w.findAll('[data-slot="scheduler-event"]')).toHaveLength(1)
  })

  it('shows the icon of a day only while it is clickable, next to the number if it has events', () => {
    const actionsWith = (readonly: boolean) =>
      mount(Scheduler, {
        props: {
          events: [
            {
              id: 'taken',
              title: 'Taken',
              start: new Date(2026, 5, 15, 9),
              end: new Date(2026, 5, 15, 10)
            }
          ],
          readonly,
          defaultView: 'month',
          defaultAnchor: new Date(2026, 5, 15)
        },
        slots: {
          default: () =>
            h(SchedulerMonthView, { dayMark: () => ({ class: '', label: 'Free', icon: 'plus' }) })
        }
      }).findAll('[data-slot="scheduler-month-day-action"]')
    const icons = actionsWith(false)
    expect(icons).toHaveLength(42)
    expect(icons.filter((icon) => icon.classes().includes('left-1'))).toHaveLength(1)
    expect(actionsWith(true)).toHaveLength(0)
  })

  it('highlights the number of today only', () => {
    const today = new Date()
    const w = mount(Scheduler, {
      props: { events: [], defaultView: 'month', defaultAnchor: today },
      slots: { default: () => h(SchedulerMonthView) }
    })
    const current = w.findAll('[aria-current="date"]')
    expect(current.map((number) => number.text())).toEqual([String(today.getDate())])
    expect(current[0].classes()).toContain('bg-brand-700')
    expect(w.findAll('[data-slot="scheduler-month-day-number"].bg-brand-700')).toHaveLength(1)
  })

  describe('a day with more events than fit', () => {
    const mountDay = () =>
      mount(Scheduler, {
        props: {
          // Out of order, as a server may send them.
          events: [13, 9, 17, 11, 15].map((hour) => ({
            id: `at-${hour}`,
            title: `At ${hour}`,
            start: new Date(2026, 5, 15, hour),
            end: new Date(2026, 5, 15, hour + 1)
          })),
          defaultView: 'month',
          defaultAnchor: new Date(2026, 5, 15),
          locale: 'en-US'
        },
        slots: { default: () => h(SchedulerMonthView) },
        attachTo: document.body
      })
    const titles = (root: ParentNode) =>
      Array.from(root.querySelectorAll('[data-slot="scheduler-event"]')).map(
        (card) => card.querySelector('.font-semibold')?.textContent
      )
    const list = () => document.querySelector('[data-slot="scheduler-month-day-events"]')

    it('shows the earliest ones in its cell', () => {
      const w = mountDay()
      expect(titles(w.element)).toEqual(['At 9', 'At 11', 'At 13'])
      w.unmount()
    })

    it('lists all of them from its "+N more", without clicking the day', async () => {
      const w = mountDay()
      const more = w.find('[data-slot="scheduler-month-more"]')
      expect(more.attributes('aria-label')).toBe('+2 more, Monday, June 15, 2026')
      await more.trigger('click')
      await nextTick()

      expect(titles(list()!)).toEqual(['At 9', 'At 11', 'At 13', 'At 15', 'At 17'])
      expect(list()!.contains(document.activeElement)).toBe(true)
      expect(w.emitted('cellClick')).toBeUndefined()
      w.unmount()
    })

    it('opens an event of the list like one of the cell', async () => {
      const w = mountDay()
      await w.find('[data-slot="scheduler-month-more"]').trigger('click')
      await nextTick()
      list()!.querySelectorAll<HTMLElement>('[data-slot="scheduler-event"]')[4].click()

      expect(w.emitted('eventClick')).toMatchObject([[{ event: { id: 'at-17' } }]])
      expect(w.emitted('cellClick')).toBeUndefined()
      w.unmount()
    })
  })

  it('marks a day with its class and label', () => {
    const dayMark = (day: Date) =>
      day.getDate() === 15 && day.getMonth() === 5
        ? { class: 'bg-error-50', label: 'Full' }
        : undefined
    const w = mount(Scheduler, {
      props: { events: [], defaultView: 'month', defaultAnchor: new Date(2026, 5, 15) },
      slots: { default: () => h(SchedulerMonthView, { dayMark }) }
    })
    expect(w.findAll('[data-slot="scheduler-month-day"].bg-error-50')).toHaveLength(1)
    expect(w.findAll('[data-slot="scheduler-month-day-number"]')[14].text()).toBe('15, Full')
  })
})

import SchedulerDragGhost from './SchedulerDragGhost.vue'

describe('SchedulerDayView — drag-to-create', () => {
  it('pointerdown + pointermove + pointerup with movement emits dragCreate', async () => {
    const w = mount(Scheduler, {
      props: {
        events: [],
        defaultView: 'day',
        defaultAnchor: new Date(2026, 5, 8),
        snapToMinutes: 15
      },
      slots: { default: () => h(SchedulerDayView) },
      attachTo: document.body
    })
    const lane = w.find('[data-slot="scheduler-day-column"]')
    const rect = {
      top: 0,
      left: 0,
      height: 240,
      width: 100,
      right: 100,
      bottom: 240,
      x: 0,
      y: 0,
      toJSON: () => ({})
    }
    ;(lane.element as HTMLElement).getBoundingClientRect = () => rect as DOMRect

    await lane.trigger('pointerdown', { clientY: 90, pointerId: 1 })
    await lane.trigger('pointermove', { clientY: 100, pointerId: 1 })
    await lane.trigger('pointerup', { clientY: 100, pointerId: 1 })

    const emitted = w.emitted('dragCreate')
    expect(emitted).toBeTruthy()
    const payload = emitted![0][0] as any
    expect(payload.start.getHours()).toBe(9)
    expect(payload.end.getHours()).toBe(10)
    w.unmount()
  })

  it('readonly disables drag (no emission)', async () => {
    const w = mount(Scheduler, {
      props: {
        events: [],
        defaultView: 'day',
        defaultAnchor: new Date(2026, 5, 8),
        readonly: true
      },
      slots: { default: () => h(SchedulerDayView) },
      attachTo: document.body
    })
    const lane = w.find('[data-slot="scheduler-day-column"]')
    await lane.trigger('pointerdown', { clientY: 90, pointerId: 1 })
    await lane.trigger('pointermove', { clientY: 100, pointerId: 1 })
    await lane.trigger('pointerup', { clientY: 100, pointerId: 1 })
    expect(w.emitted('dragCreate')).toBeFalsy()
    w.unmount()
  })

  it('disabledSplitIds blocks the drag on that split', async () => {
    const w = mount(Scheduler, {
      props: {
        events: [],
        defaultView: 'day',
        defaultAnchor: new Date(2026, 5, 8),
        splits: [
          { id: 'a', label: 'A' },
          { id: 'b', label: 'B' }
        ],
        disabledSplitIds: ['b']
      },
      slots: { default: () => h(SchedulerDayView) },
      attachTo: document.body
    })
    const laneB = w.find('[data-slot="scheduler-day-column"][data-split-id="b"]')
    await laneB.trigger('pointerdown', { clientY: 50, pointerId: 1 })
    await laneB.trigger('pointermove', { clientY: 80, pointerId: 1 })
    await laneB.trigger('pointerup', { clientY: 80, pointerId: 1 })
    expect(w.emitted('dragCreate')).toBeFalsy()
    w.unmount()
  })
})

describe('SchedulerDragGhost', () => {
  it('does not render when dragRange is null', () => {
    const w = mount(Scheduler, {
      props: { events: [] },
      slots: { default: () => h(SchedulerDragGhost) }
    })
    expect(w.find('[data-slot="scheduler-drag-ghost"]').exists()).toBe(false)
  })
})

describe('Keyboard navigation', () => {
  it('Esc cancels an in-progress dragRange', async () => {
    const w = mount(Scheduler, {
      props: { events: [], defaultView: 'day', defaultAnchor: new Date(2026, 5, 8) },
      slots: { default: () => h(SchedulerDayView) },
      attachTo: document.body
    })
    const lane = w.find('[data-slot="scheduler-day-column"]')
    const rect = {
      top: 0,
      left: 0,
      height: 240,
      width: 100,
      right: 100,
      bottom: 240,
      x: 0,
      y: 0,
      toJSON: () => ({})
    }
    ;(lane.element as HTMLElement).getBoundingClientRect = () => rect as DOMRect
    await lane.trigger('pointerdown', { clientY: 90, pointerId: 1 })
    await lane.trigger('pointermove', { clientY: 120, pointerId: 1 })
    await w.find('[data-slot="scheduler-day-view"]').trigger('keydown', { key: 'Escape' })
    await lane.trigger('pointerup', { clientY: 120, pointerId: 1 })
    // The browser then clicks the cell pressed.
    await w.findAll('[data-slot="scheduler-day-cell"]')[3].trigger('click')
    expect(w.emitted('dragCreate')).toBeFalsy()
    expect(w.emitted('cellClick')).toBeFalsy()
    w.unmount()
  })

  it('week view is keyboard-focusable (outer Scheduler provides the aria-label)', () => {
    const w = mount(Scheduler, {
      props: { events: [], defaultView: 'week' },
      slots: { default: () => h(SchedulerWeekView) }
    })
    const view = w.find('[data-slot="scheduler-week-view"]')
    expect(view.attributes('tabindex')).toBe('0')
    // The outer Scheduler (role="region") provides the aria-label for AT
    const region = w.find('[data-slot="scheduler"]')
    expect(region.attributes('aria-label')).toBeTruthy()
  })

  it('month view uses ARIA grid pattern with rows and gridcells', () => {
    const w = mount(Scheduler, {
      props: {
        events: [],
        defaultView: 'month',
        defaultAnchor: new Date(2026, 5, 15)
      },
      slots: { default: () => h(SchedulerMonthView) }
    })
    const grid = w.find('[data-slot="scheduler-month-view"]')
    expect(grid.attributes('role')).toBe('grid')
    // 6 week rows + 1 weekday header row = 7 row roles total
    expect(w.findAll('[role="row"]')).toHaveLength(7)
    // 42 gridcells (6×7 days)
    expect(w.findAll('[role="gridcell"]')).toHaveLength(42)
    // 7 columnheaders
    expect(w.findAll('[role="columnheader"]')).toHaveLength(7)
  })
})

describe('Empty state', () => {
  it('does NOT render anything by default when events is empty (grid stays interactive)', () => {
    const w = mount(Scheduler, {
      props: { events: [], defaultView: 'week' },
      slots: { default: () => h(SchedulerWeekView) }
    })
    expect(w.find('[data-test="custom-empty"]').exists()).toBe(false)
    // The view (grid) still renders so users can click cells to create events
    expect(w.find('[data-slot="scheduler-week-view"]').exists()).toBe(true)
  })

  it('renders #empty slot when events is empty and slot is provided', () => {
    const w = mount(Scheduler, {
      props: { events: [] },
      slots: {
        default: () => h(SchedulerWeekView),
        empty: () => h('div', { 'data-test': 'custom-empty' }, 'No bookings today')
      }
    })
    expect(w.find('[data-test="custom-empty"]').exists()).toBe(true)
  })

  it('does NOT render #empty slot when events are present', () => {
    const w = mount(Scheduler, {
      props: {
        events: [
          {
            id: 'e1',
            start: new Date(2026, 5, 8, 9, 0),
            end: new Date(2026, 5, 8, 10, 0),
            title: 'X'
          }
        ],
        defaultView: 'week',
        defaultAnchor: new Date(2026, 5, 8)
      },
      slots: {
        default: () => h(SchedulerWeekView),
        empty: () => h('div', { 'data-test': 'custom-empty' }, 'No bookings today')
      }
    })
    expect(w.find('[data-test="custom-empty"]').exists()).toBe(false)
  })
})

describe('Event slot forwarding through views', () => {
  it('SchedulerWeekView #event slot replaces default event render', () => {
    const event = {
      id: 'e1',
      start: new Date(2026, 5, 8, 9, 0),
      end: new Date(2026, 5, 8, 10, 0),
      title: 'Standup'
    }
    const w = mount(Scheduler, {
      props: { events: [event], defaultView: 'week', defaultAnchor: new Date(2026, 5, 8) },
      slots: {
        default: () =>
          h(
            SchedulerWeekView,
            {},
            {
              event: ({ event: e }: { event: typeof event }) =>
                h('div', { 'data-test': 'custom-event' }, `WK:${e.title}`)
            }
          )
      }
    })
    expect(w.find('[data-test="custom-event"]').exists()).toBe(true)
    expect(w.find('[data-test="custom-event"]').text()).toBe('WK:Standup')
  })

  it('SchedulerDayView #event slot replaces default event render', () => {
    const event = {
      id: 'e1',
      start: new Date(2026, 5, 8, 9, 0),
      end: new Date(2026, 5, 8, 10, 0),
      title: 'Standup'
    }
    const w = mount(Scheduler, {
      props: { events: [event], defaultView: 'day', defaultAnchor: new Date(2026, 5, 8) },
      slots: {
        default: () =>
          h(
            SchedulerDayView,
            {},
            {
              event: ({ event: e }: { event: typeof event }) =>
                h('div', { 'data-test': 'custom-event' }, `D:${e.title}`)
            }
          )
      }
    })
    expect(w.find('[data-test="custom-event"]').exists()).toBe(true)
    expect(w.find('[data-test="custom-event"]').text()).toBe('D:Standup')
  })

  it('SchedulerMonthView #event slot replaces default event render', () => {
    const event = {
      id: 'e1',
      start: new Date(2026, 5, 10, 9, 0),
      end: new Date(2026, 5, 10, 10, 0),
      title: 'Standup'
    }
    const w = mount(Scheduler, {
      props: { events: [event], defaultView: 'month', defaultAnchor: new Date(2026, 5, 10) },
      slots: {
        default: () =>
          h(
            SchedulerMonthView,
            {},
            {
              event: ({ event: e }: { event: typeof event }) =>
                h('div', { 'data-test': 'custom-event' }, `M:${e.title}`)
            }
          )
      }
    })
    expect(w.find('[data-test="custom-event"]').exists()).toBe(true)
    expect(w.find('[data-test="custom-event"]').text()).toBe('M:Standup')
  })
})

describe('View switching', () => {
  it('only the view matching ctx.view renders when all 3 are mounted', async () => {
    const w = mount(Scheduler, {
      props: { events: [], defaultView: 'week' },
      slots: {
        default: () => [h(SchedulerDayView), h(SchedulerWeekView), h(SchedulerMonthView)]
      }
    })
    expect(w.find('[data-slot="scheduler-week-view"]').exists()).toBe(true)
    expect(w.find('[data-slot="scheduler-day-view"]').exists()).toBe(false)
    expect(w.find('[data-slot="scheduler-month-view"]').exists()).toBe(false)
  })

  it('switching view via ViewSwitcher swaps which view renders', async () => {
    const w = mount(Scheduler, {
      props: { events: [], defaultView: 'week' },
      slots: {
        default: () => [
          h(SchedulerViewSwitcher),
          h(SchedulerDayView),
          h(SchedulerWeekView),
          h(SchedulerMonthView)
        ]
      }
    })
    const dayBtn = w
      .findAll('[data-slot="scheduler-view-switcher"] button')
      .find((b) => b.text().toLowerCase().includes('day'))!
    await dayBtn.trigger('click')
    expect(w.find('[data-slot="scheduler-day-view"]').exists()).toBe(true)
    expect(w.find('[data-slot="scheduler-week-view"]').exists()).toBe(false)
    expect(w.find('[data-slot="scheduler-month-view"]').exists()).toBe(false)
  })
})

describe('Opening hour', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  const openAt = (now: Date, props: Record<string, unknown> = {}) => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(now)
    return mountWithContextProbe({ events: [], ...props }).ctx()
  }

  it('opens two hours before now, so the current-time line is on screen', () => {
    expect(openAt(new Date(2026, 5, 15, 14, 30)).scrollToHour.value).toBe(12)
  })

  it('opens at the start of the day shortly after midnight', () => {
    expect(openAt(new Date(2026, 5, 15, 1, 10)).scrollToHour.value).toBe(0)
  })

  it('stays inside the hour range', () => {
    const hourRange = [8, 18]
    expect(openAt(new Date(2026, 5, 15, 22, 0), { hourRange }).scrollToHour.value).toBe(17)
    expect(openAt(new Date(2026, 5, 15, 7, 0), { hourRange }).scrollToHour.value).toBe(8)
  })

  it('opens on the hour it is given', () => {
    expect(openAt(new Date(2026, 5, 15, 14, 30), { scrollToHour: 6 }).scrollToHour.value).toBe(6)
  })

  it.each([
    ['week', SchedulerWeekView, 'scheduler-week-view'],
    ['day', SchedulerDayView, 'scheduler-day-view']
  ] as const)('scrolls the %s view down to that hour', async (view, component, slot) => {
    const HOUR_PX = 40
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement
    ) {
      const index = Array.from(this.parentElement?.children ?? []).indexOf(this)
      const top = this.dataset.slot === 'scheduler-time-axis-cell' ? index * HOUR_PX : 0
      return { top, bottom: top + HOUR_PX, height: HOUR_PX } as DOMRect
    })
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(2026, 5, 15, 14, 30))
    const w = mount(Scheduler, {
      props: { events: [], defaultView: view },
      slots: { default: () => h(component) },
      attachTo: document.body
    })
    await nextTick()
    expect((w.find(`[data-slot="${slot}"]`).element as HTMLElement).scrollTop).toBe(12 * HOUR_PX)
    w.unmount()
  })
})

describe('Day headers', () => {
  it('month view names the weekday only, without the day of the month', () => {
    const w = mount(Scheduler, {
      props: {
        events: [],
        defaultView: 'month',
        defaultAnchor: new Date(2026, 10, 15),
        locale: 'ca-ES'
      },
      slots: { default: () => h(SchedulerMonthView) }
    })
    const headers = w.findAll('[role="columnheader"]').map((header) => header.text())
    expect(headers[0]).toBe('dl.')
    expect(headers.filter((label) => /\d/.test(label))).toEqual([])
  })

  it('week view highlights the header of today only', () => {
    const today = new Date()
    const w = mount(Scheduler, {
      props: { events: [], defaultView: 'week', defaultAnchor: today },
      slots: { default: () => h(SchedulerWeekView) }
    })
    const current = w.findAll('[data-slot="scheduler-week-day-header"] [aria-current="date"]')
    expect(current).toHaveLength(1)
    expect(current[0].text()).toContain(String(today.getDate()))
    expect(current[0].classes()).toContain('bg-brand-700')
  })

  it('day view highlights its header on today only', async () => {
    const today = new Date()
    const w = mount(Scheduler, {
      props: { events: [], defaultView: 'day', anchor: today },
      slots: { default: () => h(SchedulerDayView) }
    })
    const label = () => w.find('[data-slot="scheduler-day-label"]')
    expect(label().attributes('aria-current')).toBe('date')
    expect(label().classes()).toContain('bg-brand-700')

    await w.setProps({
      anchor: new Date(today.getFullYear(), today.getMonth(), today.getDate() + 1)
    })
    expect(label().attributes('aria-current')).toBeUndefined()
    expect(label().classes()).not.toContain('bg-brand-700')
  })

  it('week view keeps the day of the month next to the weekday', () => {
    const w = mount(Scheduler, {
      props: {
        events: [],
        defaultView: 'week',
        defaultAnchor: new Date(2026, 9, 26),
        locale: 'en-US'
      },
      slots: { default: () => h(SchedulerWeekView) }
    })
    const first = w.find('[data-slot="scheduler-week-day-header"]').text()
    expect(first).toContain('Mon')
    expect(first).toContain('26')
  })
})

describe('Background events', () => {
  const day = new Date(2026, 5, 8)
  const window: TSchedulerEvent = {
    id: 'window',
    start: new Date(2026, 5, 8, 8, 0),
    end: new Date(2026, 5, 8, 12, 0),
    title: 'Available',
    variant: 'success',
    background: true
  }
  const booking: TSchedulerEvent = {
    id: 'booking',
    start: new Date(2026, 5, 8, 9, 0),
    end: new Date(2026, 5, 8, 10, 0),
    title: 'Booking'
  }
  const mountWeek = () =>
    mount(Scheduler, {
      props: { events: [window, booking], defaultView: 'week', defaultAnchor: day },
      slots: { default: () => h(SchedulerWeekView) }
    })

  it('keeps a background event out of the tab order and away from assistive tech', () => {
    const el = mountWeek().find('[data-slot="scheduler-event"][data-background]')
    expect(el.text()).toContain('Available')
    expect(el.attributes('role')).toBeUndefined()
    expect(el.attributes('tabindex')).toBeUndefined()
    expect(el.attributes('aria-label')).toBeUndefined()
  })

  it('does not open a background event when it is clicked', async () => {
    const w = mountWeek()
    await w.find('[data-slot="scheduler-event"][data-background]').trigger('click')
    expect(w.emitted('eventClick')).toBeFalsy()
  })

  it('draws the background event under the booking that overlaps it', () => {
    const w = mountWeek()
    const zIndex = (selector: string) =>
      Number((w.find(selector).element as HTMLElement).style.zIndex)
    expect(zIndex('[data-slot="scheduler-event"][data-background]')).toBeLessThan(
      zIndex('[data-slot="scheduler-event"]:not([data-background])')
    )
  })
})

describe('Blocked background events', () => {
  const day = new Date(2026, 5, 8)
  const gap: TSchedulerEvent = {
    id: 'gap',
    start: new Date(2026, 5, 8, 8, 0),
    end: new Date(2026, 5, 8, 12, 0),
    title: 'Unavailable',
    variant: 'destructive',
    class: 'pointer-events-auto cursor-not-allowed',
    background: true
  }
  const booking: TSchedulerEvent = {
    id: 'booking',
    start: new Date(2026, 5, 8, 9, 0),
    end: new Date(2026, 5, 8, 10, 0),
    title: 'Booking'
  }
  const mountWeek = () =>
    mount(Scheduler, {
      props: { events: [gap, booking], defaultView: 'week', defaultAnchor: day },
      slots: { default: () => h(SchedulerWeekView) }
    })

  it('starts no drag on the gap, so nothing can be created over it', async () => {
    const w = mountWeek()
    const el = w.find('[data-slot="scheduler-event"][data-background]')
    await el.trigger('pointerdown', { clientY: 100, pointerId: 1 })
    await el.trigger('pointerup', { clientY: 200, pointerId: 1 })
    expect(w.emitted('dragCreate')).toBeFalsy()
    expect(w.emitted('cellClick')).toBeFalsy()
  })

  it('leaves a booking over the gap on top, clickable and without the blocked cursor', async () => {
    const w = mountWeek()
    const gapEl = w.find('[data-slot="scheduler-event"][data-background]')
    const bookingEl = w.find('[data-slot="scheduler-event"]:not([data-background])')
    expect(Number((bookingEl.element as HTMLElement).style.zIndex)).toBeGreaterThan(
      Number((gapEl.element as HTMLElement).style.zIndex)
    )
    expect(bookingEl.classes()).not.toContain('cursor-not-allowed')
    await bookingEl.trigger('click')
    expect(w.emitted('eventClick')).toHaveLength(1)
  })
})

describe('Overlapping events', () => {
  it('sets overlapping events side by side, the later one on top', () => {
    const w = mount(Scheduler, {
      props: {
        events: [
          {
            id: 'a',
            start: new Date(2026, 5, 8, 9, 0),
            end: new Date(2026, 5, 8, 11, 0),
            title: 'A'
          },
          {
            id: 'b',
            start: new Date(2026, 5, 8, 10, 0),
            end: new Date(2026, 5, 8, 12, 0),
            title: 'B'
          }
        ],
        defaultView: 'week',
        defaultAnchor: new Date(2026, 5, 8)
      },
      slots: { default: () => h(SchedulerWeekView) }
    })
    const [a, b] = w
      .findAll('[data-slot="scheduler-event"]')
      .map((event) => (event.element as HTMLElement).style)
    expect(a.left).not.toBe(b.left)
    expect(Number(b.zIndex)).toBeGreaterThan(Number(a.zIndex))
  })

  it('gives events that only touch the full width', () => {
    const w = mount(Scheduler, {
      props: {
        events: [
          {
            id: 'a',
            start: new Date(2026, 5, 8, 9, 0),
            end: new Date(2026, 5, 8, 10, 0),
            title: 'A'
          },
          {
            id: 'b',
            start: new Date(2026, 5, 8, 10, 0),
            end: new Date(2026, 5, 8, 11, 0),
            title: 'B'
          }
        ],
        defaultView: 'week',
        defaultAnchor: new Date(2026, 5, 8)
      },
      slots: { default: () => h(SchedulerWeekView) }
    })
    const [a, b] = w
      .findAll('[data-slot="scheduler-event"]')
      .map((event) => (event.element as HTMLElement).style)
    expect(a.left).toBe(b.left)
    expect(a.width).toBe(b.width)
  })
})

describe('Current-time line', () => {
  afterEach(() => vi.useRealTimers())

  const mountAt = (now: Date, view: 'week' | 'day', anchor: Date) => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(now)
    return mount(Scheduler, {
      props: { events: [], defaultView: view, defaultAnchor: anchor },
      slots: { default: () => h(view === 'week' ? SchedulerWeekView : SchedulerDayView) }
    })
  }

  it('marks the current time on today in the week view', () => {
    // Wednesday 10 June 2026 at noon: the third day, half way down.
    const w = mountAt(new Date(2026, 5, 10, 12, 0), 'week', new Date(2026, 5, 10))
    const days = w.findAll('[data-slot="scheduler-week-day"]')
    const line = days[2].find('[data-slot="scheduler-now-indicator"]')
    expect(line.exists()).toBe(true)
    expect((line.element as HTMLElement).style.top).toBe('50%')
    expect(line.text()).toBe('12:00 PM')
    expect(w.findAll('[data-slot="scheduler-now-indicator"]')).toHaveLength(1)
  })

  it('marks the current time in the day view', () => {
    const w = mountAt(new Date(2026, 5, 10, 6, 0), 'day', new Date(2026, 5, 10))
    const line = w.find('[data-slot="scheduler-now-indicator"]')
    expect(line.exists()).toBe(true)
    expect((line.element as HTMLElement).style.top).toBe('25%')
    expect(line.text()).toBe('06:00 AM')
  })

  it('draws the line in red with a white halo, so that it shows over the grey, the light and the dark events', () => {
    const week = mountAt(new Date(2026, 5, 10, 12, 0), 'week', new Date(2026, 5, 10))
    const day = mountAt(new Date(2026, 5, 10, 6, 0), 'day', new Date(2026, 5, 10))
    for (const w of [week, day]) {
      const line = w.find('[data-slot="scheduler-now-indicator"]')
      expect(line.classes()).toContain('bg-error-600')
      expect(line.classes()).not.toContain('bg-brand-900')
    }
  })

  it('draws no line on a week or a day that is not today', () => {
    const now = new Date(2026, 5, 10, 12, 0)
    expect(
      mountAt(now, 'week', new Date(2026, 5, 17))
        .find('[data-slot="scheduler-now-indicator"]')
        .exists()
    ).toBe(false)
    expect(
      mountAt(now, 'day', new Date(2026, 5, 11))
        .find('[data-slot="scheduler-now-indicator"]')
        .exists()
    ).toBe(false)
  })
})

describe('Drag-create snapping', () => {
  // 240px for 24 hours: 10px an hour, so clientY 93 is 09:18 and 127 is 12:42.
  it.each([
    [15, [9, 15], [12, 45]],
    [30, [9, 30], [12, 30]],
    [60, [9, 0], [13, 0]]
  ])('snaps both ends of a drag to %i minutes', async (snapToMinutes, start, end) => {
    const w = mount(Scheduler, {
      props: { events: [], defaultView: 'day', defaultAnchor: new Date(2026, 5, 8), snapToMinutes },
      slots: { default: () => h(SchedulerDayView) },
      attachTo: document.body
    })
    const lane = w.find('[data-slot="scheduler-day-column"]')
    ;(lane.element as HTMLElement).getBoundingClientRect = () =>
      ({ top: 0, height: 240 }) as DOMRect
    await lane.trigger('pointerdown', { clientY: 93, pointerId: 1 })
    await lane.trigger('pointermove', { clientY: 127, pointerId: 1 })
    await lane.trigger('pointerup', { clientY: 127, pointerId: 1 })
    const [[payload]] = w.emitted('dragCreate') as [[{ start: Date; end: Date }]]
    expect([payload.start.getHours(), payload.start.getMinutes()]).toEqual(start)
    expect([payload.end.getHours(), payload.end.getMinutes()]).toEqual(end)
    w.unmount()
  })
})

describe('SchedulerWeekView — drag-to-create across days', () => {
  // A day column is 100 pixels wide and a lane is the whole day, a pixel each minute.
  const DAY_PX = 100
  function mountWeek() {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement
    ) {
      const column = this.closest<HTMLElement>('[data-slot="scheduler-week-day"]')
      const index = column ? Array.from(column.parentElement?.children ?? []).indexOf(column) : 0
      const left = index * DAY_PX
      return { top: 0, left, right: left + DAY_PX, width: DAY_PX, height: 1440 } as DOMRect
    })
    const w = mount(Scheduler, {
      props: { events: [], defaultView: 'week', defaultAnchor: new Date(2026, 5, 10) },
      slots: { default: () => h(SchedulerWeekView) },
      attachTo: document.body
    })
    const lane = (day: number) => w.findAll('[data-slot="scheduler-week-lane"]')[day]
    // The pointer stays captured by the lane pressed, which gets every move.
    const point = (day: number, hour: number) => ({
      clientX: day * DAY_PX + DAY_PX / 2,
      clientY: hour * 60,
      pointerId: 1
    })
    return { w, lane, point }
  }
  afterEach(() => vi.restoreAllMocks())

  it.each([
    ['into the next day', 2, 22, 3, 2],
    ['back into the day before', 3, 2, 2, 22]
  ])('emits a range that runs %s', async (_, fromDay, fromHour, toDay, toHour) => {
    const { w, lane, point } = mountWeek()
    const pressed = lane(fromDay)

    await pressed.trigger('pointerdown', point(fromDay, fromHour))
    await pressed.trigger('pointermove', point(toDay, toHour))
    await pressed.trigger('pointerup', point(toDay, toHour))

    const [[payload]] = w.emitted('dragCreate') as [[{ start: Date; end: Date }]]
    expect([payload.start.getDate(), payload.start.getHours()]).toEqual([
      payload.end.getDate() - 1,
      22
    ])
    expect(payload.end.getHours()).toBe(2)
    expect(payload.end.getTime() - payload.start.getTime()).toBe(4 * 3_600_000)
    w.unmount()
  })

  it('draws the range being dragged in every day it reaches, with its dates', async () => {
    const { w, lane, point } = mountWeek()

    await lane(2).trigger('pointerdown', point(2, 22))
    await lane(2).trigger('pointermove', point(3, 2))

    const pieces = w.findAll('[data-slot="scheduler-drag-range"]')
    expect(pieces).toHaveLength(2)
    expect(
      pieces.map((piece) => piece.element.closest('[data-slot="scheduler-week-lane"]'))
    ).toEqual([lane(2).element, lane(3).element])
    expect((pieces[0].element as HTMLElement).style.top).toBe(`${(22 / 24) * 100}%`)
    expect((pieces[0].element as HTMLElement).style.height).toBe(`${(2 / 24) * 100}%`)
    expect((pieces[1].element as HTMLElement).style.top).toBe('0%')
    expect((pieces[1].element as HTMLElement).style.height).toBe(`${(2 / 24) * 100}%`)
    expect(pieces[0].text()).toMatch(/Jun.*10:00 PM – Jun.*02:00 AM/)
    w.unmount()
  })

  it('stays in the week when the pointer goes past its last day', async () => {
    const { w, lane, point } = mountWeek()

    await lane(6).trigger('pointerdown', point(6, 20))
    await lane(6).trigger('pointermove', point(9, 23))
    await lane(6).trigger('pointerup', point(9, 23))

    const [[payload]] = w.emitted('dragCreate') as [[{ start: Date; end: Date }]]
    expect(payload.end.getTime() - payload.start.getTime()).toBe(3 * 3_600_000)
    w.unmount()
  })
})

describe('Moving and stretching events', () => {
  // Monday 8 June 2026: the week shown runs from it to Sunday 14 June.
  const at = (day: number, hours: number, minutes = 0) => new Date(2026, 5, day, hours, minutes)
  const movable: TSchedulerEvent = {
    id: 'm1',
    title: 'Movable',
    start: at(8, 9),
    end: at(8, 10),
    movable: true,
    resizable: ['start', 'end']
  }

  function mountScheduler(
    events: TSchedulerEvent[],
    props: Record<string, unknown> = {},
    view: 'day' | 'week' | 'month' = 'week'
  ) {
    return mount(Scheduler, {
      props: { events, defaultView: view, defaultAnchor: at(8, 0), ...props },
      slots: {
        default: () => [h(SchedulerWeekView), h(SchedulerDayView), h(SchedulerMonthView)]
      },
      attachTo: document.body
    })
  }

  type Wrapper = ReturnType<typeof mountScheduler>

  const card = (w: Wrapper, title = 'Movable') => {
    const found = w
      .findAll('[data-slot="scheduler-event"]')
      .filter((candidate) => candidate.text().startsWith(title))
    if (!found.length) throw new Error(`no card ${title}`)
    return found
  }
  const edges = (w: Wrapper, index = 0) =>
    card(w)
      [index].findAll('[data-edge]')
      .map((edge) => edge.attributes('data-edge'))
  const pointer = (type: string, clientX: number, clientY: number) => {
    const event = new MouseEvent(type, { bubbles: true, clientX, clientY, button: 0 })
    Object.defineProperty(event, 'pointerId', { value: 1 })
    return event
  }

  // A lane is a day of 1440 pixels, a minute each, and the pressed day column spans x 0 to 100.
  async function press(w: Wrapper, edge?: 'start' | 'end', clientX = 0) {
    const element = card(w)[0].element
    for (const slot of LAYOUT_SLOTS) {
      const box = element.closest<HTMLElement>(`[data-slot="${slot}"]`)
      if (box) {
        box.getBoundingClientRect = () => ({ top: 0, left: 0, height: 1440, width: 100 }) as DOMRect
      }
    }
    const target = edge ? element.querySelector(`[data-edge="${edge}"]`) : element
    if (!target) throw new Error(`no ${edge} edge`)
    target.dispatchEvent(pointer('pointerdown', clientX, 0))
  }
  async function move(dx: number, dy: number) {
    window.dispatchEvent(pointer('pointermove', dx, dy))
    await nextTick()
  }
  async function release(dx: number, dy: number) {
    window.dispatchEvent(pointer('pointerup', dx, dy))
    await nextTick()
  }
  async function drag(w: Wrapper, dx: number, dy: number, edge?: 'start' | 'end') {
    await press(w, edge)
    await move(dx, dy)
    await release(dx, dy)
  }
  const LAYOUT_SLOTS = ['scheduler-week-lane', 'scheduler-day-column', 'scheduler-week-day']

  const changes = (w: Wrapper) =>
    (
      (w.emitted('eventChange') ?? []) as [
        { event: TSchedulerEvent; start: Date; end: Date; kind: string }
      ][]
    ).map(([change]) => ({
      id: change.event.id,
      start: change.start,
      end: change.end,
      kind: change.kind
    }))

  it('moves an event by whole snap steps', async () => {
    const w = mountScheduler([movable])

    await drag(w, 0, 50)

    expect(changes(w)).toEqual([
      { id: 'm1', start: at(8, 9, 45), end: at(8, 10, 45), kind: 'move' }
    ])
    w.unmount()
  })

  it('emits the event it was given, not the one drawn while dragging', async () => {
    const w = mountScheduler([movable])

    await drag(w, 0, 60)

    const [[change]] = w.emitted('eventChange') as [[{ event: TSchedulerEvent }]]
    expect(change.event).toEqual(movable)
    w.unmount()
  })

  it('stretches the end to the snap grid, keeping the start', async () => {
    const w = mountScheduler([movable])

    await drag(w, 0, 37, 'end')

    expect(changes(w)).toEqual([
      { id: 'm1', start: at(8, 9), end: at(8, 10, 30), kind: 'resize-end' }
    ])
    w.unmount()
  })

  it('never stretches the start past one snap step before the end', async () => {
    const w = mountScheduler([movable])

    await drag(w, 0, 120, 'start')

    expect(changes(w)).toEqual([
      { id: 'm1', start: at(8, 9, 45), end: at(8, 10), kind: 'resize-start' }
    ])
    w.unmount()
  })

  it('moves an event to another day in the week view, within the days shown', async () => {
    const w = mountScheduler([movable])

    await drag(w, 100, 0)
    await drag(w, 1000, 0)

    expect(changes(w).map(({ start }) => start)).toEqual([at(9, 9), at(14, 9)])
    w.unmount()
  })

  it('only changes the time in the day view', async () => {
    const w = mountScheduler([movable], {}, 'day')

    await drag(w, 100, 60)
    await drag(w, 100, 60, 'end')

    expect(changes(w)).toEqual([
      { id: 'm1', start: at(8, 10), end: at(8, 11), kind: 'move' },
      { id: 'm1', start: at(8, 9), end: at(8, 11), kind: 'resize-end' }
    ])
    w.unmount()
  })

  it('changes the day once the pointer is in the next column', async () => {
    const w = mountScheduler([movable])

    await press(w, undefined, 80)
    await move(110, 0)
    await release(110, 0)

    expect(changes(w).map(({ start }) => start)).toEqual([at(9, 9)])
    w.unmount()
  })

  it('stretches the end into a later day in the week view', async () => {
    const w = mountScheduler([movable])

    await drag(w, 100, 0, 'end')

    expect(changes(w)).toEqual([{ id: 'm1', start: at(8, 9), end: at(9, 10), kind: 'resize-end' }])
    w.unmount()
  })

  it('stretches the start into an earlier day, at the time under the pointer', async () => {
    const w = mountScheduler([{ ...movable, start: at(9, 9), end: at(9, 10) }])

    await drag(w, -100, 120, 'start')

    expect(changes(w)).toEqual([
      { id: 'm1', start: at(8, 11), end: at(9, 10), kind: 'resize-start' }
    ])
    w.unmount()
  })

  it('keeps an end stretched into an earlier day one snap step after the start', async () => {
    const w = mountScheduler([{ ...movable, start: at(9, 9), end: at(9, 10) }])

    await drag(w, -100, 0, 'end')

    expect(changes(w)).toEqual([
      { id: 'm1', start: at(9, 9), end: at(9, 9, 15), kind: 'resize-end' }
    ])
    w.unmount()
  })

  it('keeps a stretched edge inside the days shown', async () => {
    const w = mountScheduler([movable])

    await drag(w, 1000, 0, 'end')

    expect(changes(w).map(({ end }) => end)).toEqual([at(14, 10)])
    w.unmount()
  })

  it('shows the event where it would land while it is dragged', async () => {
    const w = mountScheduler([movable])

    await press(w)
    await move(0, 60)

    expect(card(w)[0].attributes('data-dragging')).toBe('true')
    expect(card(w)[0].text()).toContain(
      `${new Intl.DateTimeFormat('en-US', { hour: '2-digit', minute: '2-digit' }).format(at(8, 10))}`
    )
    await release(0, 60)
    expect(card(w)[0].attributes('data-dragging')).toBeUndefined()
    w.unmount()
  })

  it('emits nothing for a press that does not move', async () => {
    const w = mountScheduler([movable])

    await drag(w, 2, 2)

    expect(w.emitted('eventChange')).toBeFalsy()
    w.unmount()
  })

  it('cancels the drag on Escape and puts the event back', async () => {
    const w = mountScheduler([movable])

    await press(w)
    await move(0, 60)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await nextTick()
    await release(0, 60)

    expect(w.emitted('eventChange')).toBeFalsy()
    expect(card(w)[0].attributes('data-dragging')).toBeUndefined()
    w.unmount()
  })

  it('swallows the click that ends a drag, but not the next one', async () => {
    const w = mountScheduler([movable])

    await drag(w, 0, 60)
    await card(w)[0].trigger('click')
    await card(w)[0].trigger('click')

    expect(w.emitted('eventClick')).toHaveLength(1)
    w.unmount()
  })

  it('offers no handles and no drag on events that cannot change', async () => {
    const fixed = { ...movable, movable: false, resizable: [] }
    for (const [events, props] of [
      [[fixed], {}],
      [[movable], { readonly: true }],
      [[{ ...movable, background: true }], {}]
    ] as [TSchedulerEvent[], Record<string, unknown>][]) {
      const w = mountScheduler(events, props)

      expect(edges(w)).toEqual([])
      await drag(w, 0, 60)

      expect(w.emitted('eventChange')).toBeFalsy()
      w.unmount()
    }
  })

  it('offers no handles in the month view', () => {
    const w = mountScheduler([movable], {}, 'month')

    expect(edges(w)).toEqual([])
    w.unmount()
  })

  it('offers each edge only on the day it falls in', () => {
    const w = mountScheduler([{ ...movable, start: at(8, 22), end: at(9, 2) }])

    expect([edges(w, 0), edges(w, 1)]).toEqual([['start'], ['end']])
    w.unmount()
  })

  it('offers no handles on an event too short to stretch', () => {
    const w = mountScheduler([{ ...movable, end: at(8, 9, 15) }])

    expect(edges(w)).toEqual([])
    expect(card(w)[0].classes()).toContain('cursor-grab')
    w.unmount()
  })
})

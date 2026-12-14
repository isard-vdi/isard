import type { Meta, StoryObj } from '@storybook/vue3-vite'
import { ref } from 'vue'
import {
  Scheduler,
  SchedulerToolbar,
  SchedulerWeekView,
  SchedulerDayView,
  SchedulerMonthView
} from '.'
import type {
  SchedulerCreatePayload,
  SchedulerEvent,
  SchedulerEventChange,
  SchedulerSplit
} from './types'

const meta: Meta<typeof Scheduler> = {
  title: 'Calendar/Scheduler',
  component: Scheduler
}
export default meta

type Story = StoryObj<typeof Scheduler>

const anchor = new Date(2026, 5, 10) // Wed June 10

const baseEvents: SchedulerEvent[] = [
  {
    id: 'e1',
    start: new Date(2026, 5, 8, 9, 0),
    end: new Date(2026, 5, 8, 10, 30),
    title: 'Standup'
  },
  {
    id: 'e2',
    start: new Date(2026, 5, 9, 11, 0),
    end: new Date(2026, 5, 9, 12, 0),
    title: 'Design review',
    variant: 'success'
  },
  {
    id: 'e3',
    start: new Date(2026, 5, 10, 14, 0),
    end: new Date(2026, 5, 10, 15, 0),
    title: 'Client call',
    variant: 'warning'
  }
]

export const Default: Story = {
  render: () => ({
    components: {
      Scheduler,
      SchedulerToolbar,
      SchedulerDayView,
      SchedulerWeekView,
      SchedulerMonthView
    },
    setup() {
      const anchorRef = ref(anchor)
      const view = ref<'day' | 'week' | 'month'>('week')
      return { anchorRef, view, events: baseEvents }
    },
    template: `
      <div style="height: 600px;">
        <Scheduler v-model:view="view" v-model:anchor="anchorRef" :events="events">
          <SchedulerToolbar />
          <SchedulerDayView />
          <SchedulerWeekView />
          <SchedulerMonthView />
        </Scheduler>
      </div>
    `
  })
}

const splitsExample: SchedulerSplit[] = [
  { id: 'events', label: 'Bookings' },
  { id: 'availability', label: 'Available', variant: 'accent' }
]

const splitEvents: SchedulerEvent[] = [
  { ...baseEvents[0], splitId: 'events' },
  { ...baseEvents[1], splitId: 'events' },
  {
    id: 'a1',
    start: new Date(2026, 5, 8, 8, 0),
    end: new Date(2026, 5, 8, 12, 0),
    title: 'Available slot',
    variant: 'success',
    splitId: 'availability'
  },
  {
    id: 'a2',
    start: new Date(2026, 5, 10, 14, 0),
    end: new Date(2026, 5, 10, 18, 0),
    title: 'Overridable',
    variant: 'warning',
    splitId: 'availability'
  }
]

export const WithSplits: Story = {
  render: () => ({
    components: {
      Scheduler,
      SchedulerToolbar,
      SchedulerDayView,
      SchedulerWeekView,
      SchedulerMonthView
    },
    setup() {
      const anchorRef = ref(anchor)
      const view = ref<'day' | 'week' | 'month'>('week')
      return { anchorRef, view, events: splitEvents, splits: splitsExample }
    },
    template: `
      <div style="height: 600px;">
        <Scheduler v-model:view="view" v-model:anchor="anchorRef" :events="events" :splits="splits" :disabled-split-ids="['availability']">
          <SchedulerToolbar />
          <SchedulerDayView />
          <SchedulerWeekView />
          <SchedulerMonthView />
        </Scheduler>
      </div>
    `
  })
}

export const DayView: Story = {
  render: () => ({
    components: { Scheduler, SchedulerToolbar, SchedulerDayView },
    setup() {
      const anchorRef = ref(new Date(2026, 5, 10))
      const view = ref<'day' | 'week' | 'month'>('day')
      return { anchorRef, view, events: baseEvents.filter((e) => e.id === 'e3') }
    },
    template: `
      <div style="height: 600px;">
        <Scheduler v-model:view="view" v-model:anchor="anchorRef" :events="events" :allowed-views="['day']">
          <SchedulerToolbar />
          <SchedulerDayView />
        </Scheduler>
      </div>
    `
  })
}

export const MonthView: Story = {
  render: () => ({
    components: { Scheduler, SchedulerToolbar, SchedulerMonthView },
    setup() {
      const anchorRef = ref(new Date(2026, 5, 15))
      const view = ref<'day' | 'week' | 'month'>('month')
      const events: SchedulerEvent[] = Array.from({ length: 6 }, (_, i) => ({
        id: `e${i}`,
        start: new Date(2026, 5, 10, 9 + i, 0),
        end: new Date(2026, 5, 10, 10 + i, 0),
        title: `Meeting ${i + 1}`
      }))
      return { anchorRef, view, events }
    },
    template: `
      <div style="height: 600px;">
        <Scheduler v-model:view="view" v-model:anchor="anchorRef" :events="events" :allowed-views="['month']">
          <SchedulerToolbar />
          <SchedulerMonthView />
        </Scheduler>
      </div>
    `
  })
}

export const Readonly: Story = {
  render: () => ({
    components: {
      Scheduler,
      SchedulerToolbar,
      SchedulerDayView,
      SchedulerWeekView,
      SchedulerMonthView
    },
    setup() {
      const anchorRef = ref(anchor)
      const view = ref<'day' | 'week' | 'month'>('week')
      return { anchorRef, view, events: baseEvents }
    },
    template: `
      <div style="height: 600px;">
        <Scheduler v-model:view="view" v-model:anchor="anchorRef" :events="events" readonly>
          <SchedulerToolbar />
          <SchedulerDayView />
          <SchedulerWeekView />
          <SchedulerMonthView />
        </Scheduler>
      </div>
    `
  })
}

export const CustomHourRange: Story = {
  render: () => ({
    components: {
      Scheduler,
      SchedulerToolbar,
      SchedulerDayView,
      SchedulerWeekView,
      SchedulerMonthView
    },
    setup() {
      const anchorRef = ref(anchor)
      const view = ref<'day' | 'week' | 'month'>('week')
      return { anchorRef, view, events: baseEvents }
    },
    template: `
      <div style="height: 600px;">
        <Scheduler v-model:view="view" v-model:anchor="anchorRef" :events="events" :hour-range="[7, 19]">
          <SchedulerToolbar />
          <SchedulerDayView />
          <SchedulerWeekView />
          <SchedulerMonthView />
        </Scheduler>
      </div>
    `
  })
}

export const Empty: Story = {
  render: () => ({
    components: {
      Scheduler,
      SchedulerToolbar,
      SchedulerDayView,
      SchedulerWeekView,
      SchedulerMonthView
    },
    setup() {
      const anchorRef = ref(anchor)
      const view = ref<'day' | 'week' | 'month'>('week')
      return { anchorRef, view }
    },
    template: `
      <div style="height: 600px;">
        <Scheduler v-model:view="view" v-model:anchor="anchorRef" :events="[]">
          <SchedulerToolbar />
          <SchedulerDayView />
          <SchedulerWeekView />
          <SchedulerMonthView />
        </Scheduler>
      </div>
    `
  })
}

const variantEvents: SchedulerEvent[] = [
  {
    id: 'v1',
    start: new Date(2026, 5, 8, 9, 0),
    end: new Date(2026, 5, 8, 10, 0),
    title: 'Default',
    variant: 'default'
  },
  {
    id: 'v2',
    start: new Date(2026, 5, 9, 9, 0),
    end: new Date(2026, 5, 9, 10, 0),
    title: 'Success',
    variant: 'success'
  },
  {
    id: 'v3',
    start: new Date(2026, 5, 10, 9, 0),
    end: new Date(2026, 5, 10, 10, 0),
    title: 'Warning',
    variant: 'warning'
  },
  {
    id: 'v4',
    start: new Date(2026, 5, 11, 9, 0),
    end: new Date(2026, 5, 11, 10, 0),
    title: 'Destructive',
    variant: 'destructive'
  },
  {
    id: 'v5',
    start: new Date(2026, 5, 12, 9, 0),
    end: new Date(2026, 5, 12, 10, 0),
    title: 'Muted',
    variant: 'muted'
  }
]

export const Variants: Story = {
  render: () => ({
    components: {
      Scheduler,
      SchedulerToolbar,
      SchedulerDayView,
      SchedulerWeekView,
      SchedulerMonthView
    },
    setup() {
      const anchorRef = ref(anchor)
      const view = ref<'day' | 'week' | 'month'>('week')
      return { anchorRef, view, events: variantEvents }
    },
    template: `
      <div style="height: 600px;">
        <Scheduler v-model:view="view" v-model:anchor="anchorRef" :events="events">
          <SchedulerToolbar />
          <SchedulerDayView />
          <SchedulerWeekView />
          <SchedulerMonthView />
        </Scheduler>
      </div>
    `
  })
}

export const CustomEventSlot: Story = {
  render: () => ({
    components: {
      Scheduler,
      SchedulerToolbar,
      SchedulerDayView,
      SchedulerWeekView,
      SchedulerMonthView
    },
    setup() {
      const anchorRef = ref(anchor)
      const view = ref<'day' | 'week' | 'month'>('week')
      return { anchorRef, view, events: baseEvents }
    },
    template: `
      <div style="height: 600px;">
        <Scheduler v-model:view="view" v-model:anchor="anchorRef" :events="events">
          <SchedulerToolbar />
          <SchedulerDayView>
            <template #event="{ event }">
              <div style="padding: 4px; background: #333; color: white; border-radius: 4px;">
                <strong>{{ event.title }}</strong>
                <br />
                <small>(custom slot)</small>
              </div>
            </template>
          </SchedulerDayView>
          <SchedulerWeekView>
            <template #event="{ event }">
              <div style="padding: 4px; background: #333; color: white; border-radius: 4px;">
                <strong>{{ event.title }}</strong>
                <br />
                <small>(custom slot)</small>
              </div>
            </template>
          </SchedulerWeekView>
          <SchedulerMonthView>
            <template #event="{ event }">
              <div style="padding: 4px; background: #333; color: white; border-radius: 4px;">
                <strong>{{ event.title }}</strong>
                <br />
                <small>(custom slot)</small>
              </div>
            </template>
          </SchedulerMonthView>
        </Scheduler>
      </div>
    `
  })
}

export const LocalizedCa: Story = {
  name: 'Localized (ca)',
  render: () => ({
    components: {
      Scheduler,
      SchedulerToolbar,
      SchedulerDayView,
      SchedulerWeekView,
      SchedulerMonthView
    },
    setup() {
      const anchorRef = ref(anchor)
      const view = ref<'day' | 'week' | 'month'>('week')
      return { anchorRef, view, events: baseEvents }
    },
    template: `
      <div style="height: 600px;">
        <Scheduler v-model:view="view" v-model:anchor="anchorRef" :events="events" locale="ca">
          <SchedulerToolbar />
          <SchedulerDayView />
          <SchedulerWeekView />
          <SchedulerMonthView />
        </Scheduler>
      </div>
    `
  })
}

export const LocalizedEs: Story = {
  name: 'Localized (es)',
  render: () => ({
    components: {
      Scheduler,
      SchedulerToolbar,
      SchedulerDayView,
      SchedulerWeekView,
      SchedulerMonthView
    },
    setup() {
      const anchorRef = ref(anchor)
      const view = ref<'day' | 'week' | 'month'>('week')
      return { anchorRef, view, events: baseEvents }
    },
    template: `
      <div style="height: 600px;">
        <Scheduler v-model:view="view" v-model:anchor="anchorRef" :events="events" locale="es">
          <SchedulerToolbar />
          <SchedulerDayView />
          <SchedulerWeekView />
          <SchedulerMonthView />
        </Scheduler>
      </div>
    `
  })
}

const at = (date: number, hours: number, minutes = 0) => new Date(2026, 5, date, hours, minutes)

// Availability windows drawn behind the bookings, as the bookings adapter produces them.
const backgroundEvents: SchedulerEvent[] = [
  {
    id: 'u8a',
    start: at(8, 0),
    end: at(8, 8),
    title: 'Unavailable',
    variant: 'destructive',
    background: true
  },
  {
    id: 'w8',
    start: at(8, 8),
    end: at(8, 14),
    title: 'Available',
    variant: 'success',
    background: true
  },
  {
    id: 'u8b',
    start: at(8, 14),
    end: at(9, 10),
    title: 'Unavailable',
    variant: 'destructive',
    background: true
  },
  {
    id: 'w9',
    start: at(9, 10),
    end: at(9, 18),
    title: 'Overridable',
    variant: 'warning',
    background: true
  },
  {
    id: 'u9',
    start: at(9, 18),
    end: at(10, 0),
    title: 'Unavailable',
    variant: 'destructive',
    background: true
  },
  { id: 'b1', start: at(8, 9), end: at(8, 10, 30), title: 'Standup' },
  { id: 'b2', start: at(9, 12), end: at(9, 13), title: 'GPU session' }
]

export const BackgroundEvents: Story = {
  render: () => ({
    components: { Scheduler, SchedulerToolbar, SchedulerDayView, SchedulerWeekView },
    setup() {
      const anchorRef = ref(anchor)
      const view = ref<'day' | 'week' | 'month'>('week')
      return { anchorRef, view, events: backgroundEvents }
    },
    template: `
      <div style="height: 600px;">
        <Scheduler v-model:view="view" v-model:anchor="anchorRef" :events="events" :allowed-views="['day', 'week']" :scroll-to-hour="7">
          <SchedulerToolbar />
          <SchedulerDayView />
          <SchedulerWeekView />
        </Scheduler>
      </div>
    `
  })
}

const overlappingEvents: SchedulerEvent[] = [
  { id: 'o1', start: at(10, 9), end: at(10, 11), title: 'Lab A' },
  { id: 'o2', start: at(10, 10), end: at(10, 12), title: 'Lab B', variant: 'success' },
  { id: 'o3', start: at(10, 10, 30), end: at(10, 11, 30), title: 'Lab C', variant: 'warning' },
  { id: 'o4', start: at(10, 14), end: at(10, 15), title: 'On its own' },
  { id: 'o5', start: at(11, 9), end: at(11, 10), title: 'Back to back 1' },
  { id: 'o6', start: at(11, 10), end: at(11, 11), title: 'Back to back 2', variant: 'success' }
]

export const OverlappingEvents: Story = {
  render: () => ({
    components: { Scheduler, SchedulerToolbar, SchedulerDayView, SchedulerWeekView },
    setup() {
      const anchorRef = ref(anchor)
      const view = ref<'day' | 'week' | 'month'>('week')
      return { anchorRef, view, events: overlappingEvents }
    },
    template: `
      <div style="height: 600px;">
        <Scheduler v-model:view="view" v-model:anchor="anchorRef" :events="events" :allowed-views="['day', 'week']" :scroll-to-hour="8">
          <SchedulerToolbar />
          <SchedulerDayView />
          <SchedulerWeekView />
        </Scheduler>
      </div>
    `
  })
}

export const CoarseSnap: Story = {
  render: () => ({
    components: { Scheduler, SchedulerToolbar, SchedulerDayView, SchedulerWeekView },
    setup() {
      const anchorRef = ref(anchor)
      const view = ref<'day' | 'week' | 'month'>('week')
      const events = ref<SchedulerEvent[]>([])
      const onDragCreate = ({ start, end }: SchedulerCreatePayload) => {
        events.value = [
          ...events.value,
          { id: `new-${events.value.length}`, start, end, title: 'Dragged (whole hours)' }
        ]
      }
      return { anchorRef, view, events, onDragCreate }
    },
    template: `
      <div style="height: 600px;">
        <Scheduler v-model:view="view" v-model:anchor="anchorRef" :events="events" :snap-to-minutes="60" :allowed-views="['day', 'week']" @drag-create="onDragCreate">
          <SchedulerToolbar />
          <SchedulerDayView />
          <SchedulerWeekView />
        </Scheduler>
      </div>
    `
  })
}

const editableEvents: SchedulerEvent[] = [
  {
    id: 'm1',
    start: new Date(2026, 5, 9, 9, 0),
    end: new Date(2026, 5, 9, 11, 0),
    title: 'Move or stretch me',
    movable: true,
    resizable: ['start', 'end']
  },
  {
    id: 'm2',
    start: new Date(2026, 5, 10, 22, 0),
    end: new Date(2026, 5, 11, 2, 0),
    title: 'Across midnight',
    movable: true,
    resizable: ['start', 'end']
  },
  {
    id: 'm3',
    start: new Date(2026, 5, 11, 13, 0),
    end: new Date(2026, 5, 11, 15, 0),
    title: 'Only its end',
    variant: 'success',
    resizable: ['end']
  },
  {
    id: 'm4',
    start: new Date(2026, 5, 12, 10, 0),
    end: new Date(2026, 5, 12, 11, 0),
    title: 'Fixed',
    variant: 'muted'
  }
]

export const Editable: Story = {
  render: () => ({
    components: { Scheduler, SchedulerToolbar, SchedulerDayView, SchedulerWeekView },
    setup() {
      const anchorRef = ref(anchor)
      const view = ref<'day' | 'week' | 'month'>('week')
      const events = ref<SchedulerEvent[]>(editableEvents)
      const onEventChange = ({ event, start, end }: SchedulerEventChange) => {
        events.value = events.value.map((candidate) =>
          candidate.id === event.id ? { ...candidate, start, end } : candidate
        )
      }
      return { anchorRef, view, events, onEventChange }
    },
    template: `
      <div style="height: 600px;">
        <Scheduler v-model:view="view" v-model:anchor="anchorRef" :events="events" :allowed-views="['day', 'week']" :scroll-to-hour="8" @event-change="onEventChange">
          <SchedulerToolbar />
          <SchedulerDayView />
          <SchedulerWeekView />
        </Scheduler>
      </div>
    `
  })
}

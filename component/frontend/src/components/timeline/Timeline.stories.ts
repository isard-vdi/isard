import type { Meta, StoryObj } from '@storybook/vue3-vite'
import { ref } from 'vue'
import { TooltipProvider } from '@/components/ui/tooltip'
import {
  Timeline,
  TimelineDatePicker,
  TimelineGrid,
  TimelineTodayButton,
  TimelineZoomSwitcher
} from '.'
import type {
  TimelineCreatePayload,
  TimelineItem,
  TimelineItemChange,
  TimelineRow,
  TimelineZoom
} from './types'

const meta: Meta<typeof Timeline> = {
  title: 'Calendar/Timeline',
  component: Timeline,
  decorators: [
    () => ({
      components: { TooltipProvider },
      template: '<TooltipProvider><story /></TooltipProvider>'
    })
  ]
}
export default meta

type Story = StoryObj<typeof Timeline>

const today = new Date()
today.setHours(0, 0, 0, 0)
const at = (days: number, hours: number) => {
  const date = new Date(today)
  date.setDate(date.getDate() + days)
  date.setHours(hours)
  return date
}

const rows: TimelineRow[] = [
  { id: 't4', label: 'GPU T4', description: 'NVIDIA T4' },
  { id: 'a16', label: 'GPU A16', description: 'NVIDIA A16' },
  { id: 'l40', label: 'L40', description: 'NVIDIA L40' },
  { id: 'a10', label: 'GPU A10 multi-hypervisor A', description: 'NVIDIA A10' },
  { id: 'empty', label: 'GPU T4 Planning', description: 'NVIDIA T4' }
]

const baseItems: TimelineItem[] = [
  { id: 'running', rowId: 't4', start: at(-1, 8), end: at(1, 18), title: 'NVIDIA-T4-2Q' },
  { id: 'later', rowId: 't4', start: at(9, 0), end: at(23, 0), title: 'NVIDIA-T4-1Q' },
  {
    id: 'soon',
    rowId: 'a16',
    start: at(2, 9),
    end: at(4, 13),
    title: 'NVIDIA-A16-4Q',
    description: '2 bookings'
  },
  { id: 'short', rowId: 'a16', start: at(5, 8), end: at(5, 20), title: 'NVIDIA-A16-2Q' },
  {
    id: 'past',
    rowId: 'l40',
    start: at(-12, 8),
    end: at(-6, 14),
    title: 'NVIDIA-L40-4Q',
    variant: 'muted'
  },
  { id: 'hours', rowId: 'l40', start: at(1, 10), end: at(1, 16), title: 'NVIDIA-L40-4Q' }
]

const longItems: TimelineItem[] = [
  { id: 'long', rowId: 'a10', start: at(-20, 0), end: at(40, 0), title: 'NVIDIA-A10-2Q' },
  { id: 'years', rowId: 'empty', start: at(-900, 0), end: at(2500, 0), title: 'NVIDIA-T4-2Q' }
]

const renderTimeline = (options: {
  zoom: TimelineZoom
  items?: TimelineItem[]
  editable?: boolean
  readonly?: boolean
  locale?: string
  zoomLabels?: Partial<Record<TimelineZoom, string>>
  weekLabel?: (week: number) => string
}) => ({
  components: {
    Timeline,
    TimelineDatePicker,
    TimelineGrid,
    TimelineTodayButton,
    TimelineZoomSwitcher
  },
  setup() {
    const zoom = ref<TimelineZoom>(options.zoom)
    const editable = (item: TimelineItem): TimelineItem =>
      options.editable && item.variant !== 'muted'
        ? { ...item, movable: true, resizable: ['start', 'end'] }
        : item
    const items = ref<TimelineItem[]>((options.items ?? baseItems).map(editable))
    const onDragCreate = ({ rowId, start, end }: TimelineCreatePayload) => {
      items.value = [
        ...items.value,
        editable({ id: `new-${items.value.length}`, rowId, start, end, title: 'New item' })
      ]
    }
    const onItemChange = ({ item, start, end }: TimelineItemChange) => {
      items.value = items.value.map((other) =>
        other.id === item.id ? { ...other, start, end } : other
      )
    }
    return { zoom, items, rows, options, onDragCreate, onItemChange }
  },
  template: `
    <Timeline
      v-model:zoom="zoom"
      :rows="rows"
      :items="items"
      :readonly="options.readonly"
      :locale="options.locale"
      :week-label="options.weekLabel"
      row-header-label="GPU card"
      @drag-create="onDragCreate"
      @item-change="onItemChange"
    >
      <div class="flex flex-wrap items-center justify-between gap-2 py-2">
        <div class="flex items-center gap-2">
          <TimelineTodayButton />
          <TimelineDatePicker />
        </div>
        <TimelineZoomSwitcher :labels="options.zoomLabels" />
      </div>
      <TimelineGrid style="max-height: 520px" />
    </Timeline>
  `
})

export const Default: Story = { render: () => renderTimeline({ zoom: 'day' }) }

export const HourZoom: Story = { render: () => renderTimeline({ zoom: 'hour' }) }

export const WeekZoom: Story = { render: () => renderTimeline({ zoom: 'week' }) }

export const MonthZoom: Story = { render: () => renderTimeline({ zoom: 'month' }) }

export const Editable: Story = {
  render: () => renderTimeline({ zoom: 'day', items: [...baseItems, ...longItems], editable: true })
}

export const LongItems: Story = {
  render: () => renderTimeline({ zoom: 'hour', items: [...baseItems, ...longItems] })
}

export const Readonly: Story = { render: () => renderTimeline({ zoom: 'day', readonly: true }) }

export const LocalizedCa: Story = {
  render: () =>
    renderTimeline({
      zoom: 'week',
      locale: 'ca',
      zoomLabels: { hour: 'Hora', day: 'Dia', week: 'Setmana', month: 'Mes' },
      weekLabel: (week) => `S${week}`
    })
}

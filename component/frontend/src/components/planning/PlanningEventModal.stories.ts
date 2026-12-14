import type { Meta, StoryObj } from '@storybook/vue3-vite'

import { emptyPlanningDraft } from '@/lib/planning/schema'
import PlanningEventModal from './PlanningEventModal.vue'

const tomorrow = new Date(Date.now() + 24 * 60 * 60_000).toISOString().slice(0, 10)

const meta = {
  title: 'Planning/PlanningEventModal',
  component: PlanningEventModal,
  args: {
    open: true,
    mode: 'create',
    cards: [
      { id: 't4', name: 'GPU T4', profiles: ['NVIDIA-T4-1Q', 'NVIDIA-T4-2Q'] },
      { id: 'a16', name: 'GPU A16', profiles: ['NVIDIA-A16-2Q', 'NVIDIA-A16-4Q'] },
      { id: 'l40', name: 'L40', profiles: ['NVIDIA-L40-4Q'] }
    ],
    draft: {
      cardId: 't4',
      subitemId: '',
      startDate: tomorrow,
      startTime: '08:00',
      endDate: tomorrow,
      endTime: '20:00'
    },
    apiError: ''
  }
} satisfies Meta<typeof PlanningEventModal>

export default meta
type Story = StoryObj<typeof meta>

export const Create: Story = {}

export const MovedToNow: Story = {
  args: { movedToNow: true }
}

export const CreateEmpty: Story = {
  args: { draft: emptyPlanningDraft() }
}

export const Edit: Story = {
  args: {
    mode: 'edit',
    draft: { ...meta.args.draft, subitemId: 'NVIDIA-T4-2Q' },
    bookingsCount: 2
  }
}

const at = (hour: number) => new Date(`${tomorrow}T${String(hour).padStart(2, '0')}:00`)

export const DeleteStep: Story = {
  args: {
    ...Edit.args,
    step: {
      title: 'Delete this plan?',
      alert: { variant: 'destructive', text: 'Its 3 bookings will be cancelled.' },
      bookings: [
        {
          id: 'b1',
          user: 'jdoe',
          category: 'Default',
          title: 'Lab session',
          units: 1,
          start: at(9),
          end: at(11)
        },
        {
          id: 'b2',
          user: 'asmith',
          category: 'Default',
          title: 'Render',
          units: 2,
          start: at(12),
          end: at(14)
        },
        {
          id: 'b3',
          user: 'mgarcia',
          category: 'Research',
          title: 'Training run',
          units: 1,
          start: at(15),
          end: at(19)
        }
      ],
      action: 'Delete plan',
      danger: true
    }
  }
}

export const DeleteStepNoBookings: Story = {
  args: {
    ...Edit.args,
    step: {
      title: 'Delete this plan?',
      alert: { variant: 'warning', text: 'It has no bookings.' },
      bookings: [],
      action: 'Delete plan',
      danger: true
    }
  }
}

export const Started: Story = {
  args: {
    mode: 'edit',
    draft: { ...meta.args.draft, subitemId: 'NVIDIA-T4-2Q' },
    startLocked: true
  }
}

export const Finished: Story = {
  args: {
    mode: 'edit',
    draft: { ...meta.args.draft, subitemId: 'NVIDIA-T4-2Q' },
    readonly: true
  }
}

export const ChangeStep: Story = {
  args: {
    ...Edit.args,
    step: {
      title: 'Change this plan?',
      description: 'The plan will run from Dec 10, 2026, 8:00 AM to Dec 10, 2026, 12:00 PM.',
      alert: {
        variant: 'destructive',
        text: '1 booking falls outside the new dates and will be cancelled.'
      },
      bookings: [
        {
          id: 'b3',
          user: 'mgarcia',
          category: 'Research',
          title: 'Training run',
          units: 1,
          start: at(15),
          end: at(19)
        }
      ],
      action: 'Change plan',
      danger: true
    }
  }
}

export const ApiError: Story = {
  args: { apiError: 'Another plan already uses this GPU card at that time.' }
}

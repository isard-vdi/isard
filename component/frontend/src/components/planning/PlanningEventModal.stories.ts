import type { Meta, StoryObj } from '@storybook/vue3-vite'

import { emptyPlanningDraft } from '@/lib/planning/schema'
import PlanningEventModal from './PlanningEventModal.vue'

const tomorrow = new Date(Date.now() + 24 * 60 * 60_000).toISOString().slice(0, 10)

const meta = {
  title: 'Planning/PlanningEventModal',
  component: PlanningEventModal,
  args: {
    open: true,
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

export const ApiError: Story = {
  args: { apiError: 'Another plan already uses this GPU card at that time.' }
}

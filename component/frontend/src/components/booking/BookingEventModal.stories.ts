import type { Meta, StoryObj } from '@storybook/vue3-vite'

import BookingEventModal from './BookingEventModal.vue'

const tomorrow = new Date(Date.now() + 24 * 60 * 60_000).toISOString().slice(0, 10)

const meta = {
  title: 'Booking/BookingEventModal',
  component: BookingEventModal,
  args: {
    open: true,
    submitting: false,
    apiError: '',
    draft: {
      title: '',
      startDate: tomorrow,
      startTime: '10:00',
      endDate: tomorrow,
      endTime: '11:00'
    }
  }
} satisfies Meta<typeof BookingEventModal>

export default meta
type Story = StoryObj<typeof meta>

export const Create: Story = {}

export const EndBeforeStart: Story = {
  args: { draft: { ...meta.args.draft, endTime: '09:00' } }
}

export const ApiError: Story = {
  args: { apiError: 'The booking does not fit in requested date' }
}

export const Submitting: Story = {
  args: { submitting: true }
}

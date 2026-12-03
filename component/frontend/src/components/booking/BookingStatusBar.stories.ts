import type { ComponentPropsAndSlots, Meta, StoryObj } from '@storybook/vue3-vite'

import BookingStatusBar from './BookingStatusBar.vue'

const meta = {
  component: BookingStatusBar,
  title: 'Booking/BookingStatusBar',
  tags: ['autodocs'],
  render: (args) => ({
    components: { BookingStatusBar },
    setup() {
      return { args }
    },
    template: `<div class="p-4"><BookingStatusBar v-bind="args" /></div>`
  })
} satisfies Meta<ComponentPropsAndSlots<typeof BookingStatusBar>>

export default meta
type Story = StoryObj<typeof meta>

export const Default: Story = {
  args: {
    priority: { forbidTime: 15, maxTime: 120, maxItems: 2 },
    showAddBooking: true
  }
}

export const WithoutAddButton: Story = {
  args: {
    priority: { forbidTime: 0, maxTime: 60, maxItems: 1 },
    showAddBooking: false
  }
}

const inTwoDays = (hours: number) => {
  const date = new Date()
  date.setDate(date.getDate() + 2)
  date.setHours(hours, 0, 0, 0)
  return date.toISOString()
}

export const WithNextBooking: Story = {
  args: {
    priority: { forbidTime: 15, maxTime: 120, maxItems: 2 },
    nextBooking: { needsBooking: true, start: inTwoDays(10), end: inTwoDays(12) },
    showAddBooking: false
  }
}

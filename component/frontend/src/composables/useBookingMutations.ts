import { useMutation, useQueryClient } from '@tanstack/vue-query'
import {
  createBookingEventMutation,
  deleteBookingEventMutation,
  updateBookingEventMutation
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'

const BOOKING_QUERY_IDS = ['getUserBookings', 'getBookingDesktop', 'getBookingDeployment']

export function useBookingMutations() {
  const queryClient = useQueryClient()

  const invalidateBookingQueries = () =>
    Promise.all(
      BOOKING_QUERY_IDS.map((id) => queryClient.invalidateQueries({ queryKey: [{ _id: id }] }))
    )

  const createEvent = useMutation({
    ...createBookingEventMutation(),
    onSuccess: invalidateBookingQueries
  })

  const updateEvent = useMutation({
    ...updateBookingEventMutation(),
    onSuccess: invalidateBookingQueries
  })

  const deleteEvent = useMutation({
    ...deleteBookingEventMutation(),
    onSuccess: invalidateBookingQueries
  })

  return { createEvent, updateEvent, deleteEvent, invalidateBookingQueries }
}

import { QueryClient } from '@tanstack/vue-query'

const BOOKING_QUERY_IDS = ['getUserBookings', 'getBookingDesktop', 'getBookingDeployment']

// A burst of bookingitem events is coalesced into one refetch; the payload is
// ignored because availability depends on other items' bookings too.
let timer: ReturnType<typeof setTimeout> | null = null
const invalidateBookingQueries = (queryClient: QueryClient) => {
  if (timer) clearTimeout(timer)
  timer = setTimeout(() => {
    timer = null
    for (const id of BOOKING_QUERY_IDS) {
      queryClient.invalidateQueries({ queryKey: [{ _id: id }] })
    }
  }, 150)
}

export const bookingEventHandlers = {
  bookingitem_add: (queryClient: QueryClient, _payload: string) =>
    invalidateBookingQueries(queryClient),
  bookingitem_update: (queryClient: QueryClient, _payload: string) =>
    invalidateBookingQueries(queryClient),
  bookingitem_delete: (queryClient: QueryClient, _payload: string) =>
    invalidateBookingQueries(queryClient)
}

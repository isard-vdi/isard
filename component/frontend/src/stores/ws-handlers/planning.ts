import { QueryClient } from '@tanstack/vue-query'

const PLANNING_QUERY_IDS = ['getBookingDesktop', 'getBookingDeployment']

let timer: ReturnType<typeof setTimeout> | null = null
const invalidatePlanningQueries = (queryClient: QueryClient) => {
  if (timer) clearTimeout(timer)
  timer = setTimeout(() => {
    timer = null
    for (const id of PLANNING_QUERY_IDS) {
      queryClient.invalidateQueries({ queryKey: [{ _id: id }] })
    }
  }, 150)
}

export const planningEventHandlers = {
  plan_add: (queryClient: QueryClient, _payload: string) => invalidatePlanningQueries(queryClient),
  plan_update: (queryClient: QueryClient, _payload: string) =>
    invalidatePlanningQueries(queryClient),
  plan_delete: (queryClient: QueryClient, _payload: string) =>
    invalidatePlanningQueries(queryClient)
}

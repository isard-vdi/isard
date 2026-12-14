import { useMutation, useQueryClient } from '@tanstack/vue-query'
import {
  createPlanningMutation,
  deletePlanningMutation,
  updatePlanMutation
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'

const PLAN_QUERY_IDS = [
  'getItemPlannings',
  'getPlanBookings',
  'getBookingDesktop',
  'getBookingDeployment'
]

export function usePlanningMutations() {
  const queryClient = useQueryClient()

  const invalidatePlanQueries = () =>
    Promise.all(
      PLAN_QUERY_IDS.map((id) => queryClient.invalidateQueries({ queryKey: [{ _id: id }] }))
    )

  const createPlan = useMutation({ ...createPlanningMutation(), onSuccess: invalidatePlanQueries })
  const updatePlan = useMutation({ ...updatePlanMutation(), onSuccess: invalidatePlanQueries })
  const deletePlan = useMutation({ ...deletePlanningMutation(), onSuccess: invalidatePlanQueries })

  return { createPlan, updatePlan, deletePlan }
}

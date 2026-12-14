import * as z from 'zod'
import type { PlanBooking } from './adapter'

const dateRe = /^\d{4}-\d{2}-\d{2}$/
const timeRe = /^\d{2}:\d{2}$/

export const toLocalDate = (date: string, time: string) => new Date(`${date}T${time}`)

export const planningEventSchema = z.object({
  cardId: z.string().min(1, 'required'),
  subitemId: z.string().min(1, 'required'),
  startDate: z.string().regex(dateRe, 'required'),
  startTime: z.string().regex(timeRe, 'required'),
  endDate: z.string().regex(dateRe, 'required'),
  endTime: z.string().regex(timeRe, 'required')
})

export type PlanningDraft = z.input<typeof planningEventSchema>

export type PlanningModalMode = 'create' | 'edit'

/** A confirmation shown in place of the plan form, with the bookings it cancels. */
export interface PlanningConfirmStep {
  title: string
  description?: string
  alert: { variant: 'warning' | 'destructive'; text: string }
  bookings: PlanBooking[]
  action: string
  danger: boolean
}

export interface PlanningCardOption {
  id: string
  name: string
  profiles: string[]
}

export const emptyPlanningDraft = (): PlanningDraft => ({
  cardId: '',
  subitemId: '',
  startDate: '',
  startTime: '',
  endDate: '',
  endTime: ''
})

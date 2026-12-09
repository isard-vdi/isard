import * as z from 'zod'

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

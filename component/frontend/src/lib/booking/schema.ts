import * as z from 'zod'

export const MINIMUM_BOOKING_MINUTES = 5

const dateRe = /^\d{4}-\d{2}-\d{2}$/
const timeRe = /^\d{2}:\d{2}$/

export const toLocalDate = (date: string, time: string) => new Date(`${date}T${time}`)

export const bookingEventSchema = z
  .object({
    title: z.string().max(80, 'max-length'),
    startDate: z.string().regex(dateRe, 'required'),
    startTime: z.string().regex(timeRe, 'required'),
    endDate: z.string().regex(dateRe, 'required'),
    endTime: z.string().regex(timeRe, 'required')
  })
  .superRefine((value, ctx) => {
    const start = toLocalDate(value.startDate, value.startTime)
    const end = toLocalDate(value.endDate, value.endTime)
    if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return
    if (start < new Date()) {
      ctx.addIssue({ path: ['startDate'], code: 'custom', message: 'past-booking' })
    }
    if (end <= start) {
      ctx.addIssue({ path: ['endDate'], code: 'custom', message: 'end-before-start' })
    } else if ((end.getTime() - start.getTime()) / 60_000 < MINIMUM_BOOKING_MINUTES) {
      ctx.addIssue({ path: ['endTime'], code: 'custom', message: 'minimum-time' })
    }
  })

export type BookingEventDraft = z.input<typeof bookingEventSchema>

/** A confirmation shown in place of the booking form. */
export interface BookingConfirmStep {
  title: string
  description: string
  alert?: { variant: 'warning'; text: string }
  action: string
}

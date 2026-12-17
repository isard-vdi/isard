import { describe, expect, it } from 'vitest'

import { startBookingErrorAction } from './start-booking-error'

describe('startBookingErrorAction (B17)', () => {
  it('opens the not-enough-advanced-time modal', () => {
    expect(startBookingErrorAction('not_enough_advanced_time')).toBe('not-enough-advanced-time')
  })

  it.each(['current_plan_doesnt_match', 'not_enough_time_to_start'])(
    'opens the change-or-reserve window for %s',
    (code) => {
      expect(startBookingErrorAction(code)).toBe('change-or-reserve')
    }
  )

  // Before the fix the max-booking-date handler ignored these, so pressing
  // start did nothing; now each must surface a warning toast.
  it.each(['needs_deployment_booking', 'bookings_max_time_reached'])('warns for %s', (code) => {
    expect(startBookingErrorAction(code)).toBe('warn')
  })

  it('leaves unknown codes to the default handler', () => {
    expect(startBookingErrorAction('something_else')).toBe('none')
    expect(startBookingErrorAction(undefined)).toBe('none')
  })
})

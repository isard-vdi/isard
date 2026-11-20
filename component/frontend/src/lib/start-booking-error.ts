/**
 * How the desktops screen must react to a `GET /item/booking/max-booking-date`
 * error when starting a desktop that needs a booking. Mirrors the Vue 2
 * `checkCanStart` handler: `current_plan_doesnt_match` and
 * `not_enough_time_to_start` open the change-profile-or-reserve window; the
 * other booking-gate codes surface an error toast; anything else is left to the
 * caller's default handling.
 */
export type StartBookingErrorAction =
  | 'not-enough-advanced-time'
  | 'change-or-reserve'
  | 'warn'
  | 'none'

export function startBookingErrorAction(code: string | null | undefined): StartBookingErrorAction {
  switch (code) {
    case 'not_enough_advanced_time':
      return 'not-enough-advanced-time'
    case 'current_plan_doesnt_match':
    case 'not_enough_time_to_start':
      return 'change-or-reserve'
    case 'needs_deployment_booking':
    case 'bookings_max_time_reached':
      return 'warn'
    default:
      return 'none'
  }
}

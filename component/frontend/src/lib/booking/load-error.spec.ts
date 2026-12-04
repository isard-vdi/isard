import { describe, expect, it } from 'vitest'
import { i18n } from '@/lib/i18n'
import { bookingLoadError } from './load-error'

const t = (key: string) => i18n.global.t(key)
const composer = { t: i18n.global.t, te: i18n.global.te } as Parameters<typeof bookingLoadError>[1]

describe('bookingLoadError', () => {
  it('says why a deployment whose desktops differ has no calendar', () => {
    const err = {
      error: 'precondition_required',
      description_code: 'deployment_reservables_not_equal'
    }
    expect(bookingLoadError([err], composer)).toBe(
      t('api.booking.errors.deployment_reservables_not_equal')
    )
  })

  it('takes the first failing query that has a known code', () => {
    const unknown = { description_code: 'something_else' }
    const known = { description_code: 'deployment_reservables_not_equal' }
    expect(bookingLoadError([null, unknown, known], composer)).toBe(
      t('api.booking.errors.deployment_reservables_not_equal')
    )
  })

  it('falls back to the generic message for an unknown code, a missing item or a network error', () => {
    expect(bookingLoadError([{ description_code: 'something_else' }], composer)).toBe(
      t('api.loading-error')
    )
    expect(bookingLoadError([{ description_code: 'not_found' }], composer)).toBe(
      t('api.loading-error')
    )
    expect(bookingLoadError([new TypeError('Failed to fetch')], composer)).toBe(
      t('api.loading-error')
    )
  })
})

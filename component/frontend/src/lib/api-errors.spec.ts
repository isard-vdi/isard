import { describe, expect, it } from 'vitest'
import { createI18n, type Composer } from 'vue-i18n'

import enUS from '@/locales/en-US.json'
import { describeApiError } from './api-errors'

const i18n = createI18n({
  legacy: false,
  locale: 'en-US',
  fallbackLocale: 'en-US',
  messages: { 'en-US': enUS }
}).global as Composer

describe('describeApiError — start-desktop booking-gate codes (B17)', () => {
  // The desktop start endpoint rejects a start without a valid current booking
  // with one of these three codes; each must resolve to a specific message.
  const codes = ['desktop_not_booked', 'current_plan_doesnt_match', 'needs_deployment_booking']
  const generic = i18n.t('api.start-desktop.errors.generic')

  it.each(codes)('maps "%s" to a specific start-desktop message', (code) => {
    expect(i18n.te(`api.start-desktop.errors.${code}`)).toBe(true)
    const message = describeApiError(
      { description_code: code },
      { t: i18n.t, te: i18n.te },
      'start-desktop'
    )
    expect(message).not.toBe(generic)
    expect(message.length).toBeGreaterThan(0)
  })
})

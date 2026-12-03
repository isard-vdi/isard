import type { Composer } from 'vue-i18n'

type I18nLike = Pick<Composer, 't' | 'te'>

// `not_found` here names the missing item, while its booking message speaks of a booking.
export function bookingLoadError(errors: unknown[], i18n: I18nLike): string {
  for (const err of errors) {
    const code = (err as { description_code?: string } | null | undefined)?.description_code
    if (code && code !== 'not_found' && i18n.te(`api.booking.errors.${code}`)) {
      return i18n.t(`api.booking.errors.${code}`)
    }
  }
  return i18n.t('api.loading-error')
}

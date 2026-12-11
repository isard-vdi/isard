import { describe, expect, it } from 'vitest'

import { Locale } from '@/lib/i18n'
import { decideLocaleSync, forcedLocale, localeSwitchHidden } from '@/lib/locale-preference'

describe('decideLocaleSync', () => {
  it('forced installation locale wins and overwrites a different saved language', () => {
    expect(
      decideLocaleSync({ savedLang: 'es', forced: Locale.Català, browser: undefined })
    ).toEqual({ apply: 'ca-ES', save: 'ca' })
  })

  it('forced installation locale wins and does not re-save when it already matches', () => {
    expect(
      decideLocaleSync({ savedLang: 'ca', forced: Locale.Català, browser: undefined })
    ).toEqual({ apply: 'ca-ES' })
  })

  it('applies the saved language and does not save again', () => {
    expect(
      decideLocaleSync({ savedLang: 'ca', forced: undefined, browser: Locale.English })
    ).toEqual({ apply: 'ca-ES' })
  })

  it('falls back to the browser language and saves it when nothing is saved', () => {
    expect(
      decideLocaleSync({ savedLang: null, forced: undefined, browser: Locale.Euskara })
    ).toEqual({ apply: 'eu-ES', save: 'eu' })
  })

  it('falls back to English and saves it when the browser has no supported language', () => {
    expect(decideLocaleSync({ savedLang: null, forced: undefined, browser: undefined })).toEqual({
      apply: 'en-US',
      save: 'en'
    })
  })

  it('uses the browser language but leaves an unsupported saved language untouched', () => {
    expect(
      decideLocaleSync({ savedLang: 'pl', forced: undefined, browser: Locale.Español })
    ).toEqual({ apply: 'es-ES' })
  })
})

describe('forcedLocale', () => {
  it('is the default when the installation hides the switch', () => {
    expect(forcedLocale({ locale: { default: 'ca-ES', hide: true } })).toBe('ca-ES')
  })

  it('is undefined when the switch is not hidden', () => {
    expect(forcedLocale({ locale: { default: 'ca-ES', hide: false } })).toBeUndefined()
  })

  it('is undefined when the default is not a known locale', () => {
    expect(forcedLocale({ locale: { default: 'xx-XX', hide: true } })).toBeUndefined()
  })
})

describe('localeSwitchHidden', () => {
  it('hides the switch when the login config hides it, as the login page does', () => {
    expect(localeSwitchHidden({ locale: { default: 'ca-ES', hide: true } })).toBe(true)
  })

  it('hides the switch even when the forced default is not a known locale', () => {
    expect(localeSwitchHidden({ locale: { default: 'xx-XX', hide: true } })).toBe(true)
  })

  it('shows the switch when nothing hides it', () => {
    expect(localeSwitchHidden({ locale: { default: 'ca-ES', hide: false } })).toBe(false)
    expect(localeSwitchHidden({ locale: null })).toBe(false)
    expect(localeSwitchHidden(undefined)).toBe(false)
  })
})

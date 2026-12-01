import { createI18n } from 'vue-i18n'

import enUS from '../locales/en-US.json'

type MessageSchema = typeof enUS

const emptyLocale = {} as MessageSchema

export enum Locale {
  English = 'en-US',
  Català = 'ca-ES',
  Euskara = 'eu-ES',
  Español = 'es-ES',
  Français = 'fr-FR'
}

const localesWithoutRegion = (() => {
  const result: Record<string, Locale> = {}

  for (const locale in Locale) {
    const value = Locale[locale]

    result[value.split('-')[0]] = Locale[locale]
  }

  return result
})()

const isLocale = (locale: string): locale is Locale =>
  Object.values(Locale).includes(locale as Locale)

// TODO: Add type checking for all the other locales
export const i18n = createI18n<[MessageSchema], `${Locale}`, false>({
  legacy: false,
  locale: Locale.English,
  fallbackLocale: [Locale.English],
  messages: {
    [Locale.English]: enUS,
    [Locale.Català]: emptyLocale,
    [Locale.Euskara]: emptyLocale,
    [Locale.Español]: emptyLocale,
    [Locale.Français]: emptyLocale
  }
})

const loadLocale = async (locale: Locale) => {
  const messages = await import(`../locales/${locale}.json`)
  return messages.default || messages
}

export const setLocale = async (locale: Locale) => {
  // Load the locales
  const messages = await loadLocale(locale)
  i18n.global.setLocaleMessage(locale, messages)

  // Activate it in i18n
  i18n.global.locale.value = locale

  // Other side-effects
  document.querySelector('html')!.setAttribute('lang', locale)
}

export const localeFromLang = (lang: string | null | undefined): Locale | undefined => {
  if (!lang) return undefined
  if (isLocale(lang)) return lang

  const short = lang.split(/[-_]/)[0].toLowerCase()
  return Object.keys(localesWithoutRegion).includes(short) ? localesWithoutRegion[short] : undefined
}

export const langFromLocale = (locale: Locale): string => locale.split('-')[0]

export const browserLocale = (): Locale | undefined => {
  for (const lang of navigator.languages) {
    const locale = localeFromLang(lang)

    if (locale) return locale
  }
}

export const setBrowserLocale = async () => {
  const locale = browserLocale()

  if (locale) await setLocale(locale)
}

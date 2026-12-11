import { Locale, langFromLocale, localeFromLang } from '@/lib/i18n'

interface ForcedLocaleConfig {
  locale?: { default?: string | null; hide?: boolean } | null
}

export const localeSwitchHidden = (cfg: ForcedLocaleConfig | undefined): boolean =>
  Boolean(cfg?.locale?.hide)

export const forcedLocale = (cfg: ForcedLocaleConfig | undefined): Locale | undefined =>
  cfg?.locale?.hide ? localeFromLang(cfg.locale.default) : undefined

export const decideLocaleSync = (input: {
  savedLang: string | null | undefined
  forced: Locale | undefined
  browser: Locale | undefined
}): { apply: Locale; save?: string } => {
  const { savedLang, forced, browser } = input

  if (forced) {
    return localeFromLang(savedLang) === forced
      ? { apply: forced }
      : { apply: forced, save: langFromLocale(forced) }
  }

  const saved = localeFromLang(savedLang)
  if (saved) return { apply: saved }

  const apply = browser ?? Locale.English
  return savedLang ? { apply } : { apply, save: langFromLocale(apply) }
}

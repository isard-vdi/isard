import { afterEach, describe, expect, it, vi } from 'vitest'

import { browserLocale } from './i18n'

const withLanguages = (languages: string[]) => vi.stubGlobal('navigator', { languages })

describe('browserLocale', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('maps a regional variant to its short-code locale', () => {
    withLanguages(['es-MX'])

    expect(browserLocale()).toBe('es-ES')
  })

  it('skips an unsupported language and takes the next known short code', () => {
    withLanguages(['pt-BR', 'ca'])

    expect(browserLocale()).toBe('ca-ES')
  })

  it('returns undefined when no language is supported', () => {
    withLanguages(['zh-CN'])

    expect(browserLocale()).toBeUndefined()
  })

  it('returns an exact supported locale unchanged', () => {
    withLanguages(['eu-ES'])

    expect(browserLocale()).toBe('eu-ES')
  })
})

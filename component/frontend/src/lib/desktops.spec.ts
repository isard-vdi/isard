import { describe, expect, it } from 'vitest'
import { createI18n } from 'vue-i18n'

import { DesktopStatusEnum } from '@/gen/oas/apiv4/'
import { desktopStatusLabel } from '@/lib/desktops'
import ca from '@/locales/ca-ES.json'
import en from '@/locales/en-US.json'

const makeI18n = (locale: string) =>
  createI18n({
    legacy: false,
    locale,
    fallbackLocale: 'en-US',
    missingWarn: false,
    fallbackWarn: false,
    messages: { 'en-US': en, 'ca-ES': ca }
  }).global

describe('desktopStatusLabel', () => {
  it.each(Object.values(DesktopStatusEnum))('has an English text for "%s"', (status) => {
    const label = desktopStatusLabel(status, makeI18n('en-US'))

    expect(label).not.toContain('components.desktops')
    if (status !== DesktopStatusEnum.UNKNOWN) {
      expect(label).not.toBe(en.components.desktops['desktop-card'].status.unknown.text)
    }
  })

  it.each([
    ['Downloaded', 'Baixat'],
    ['ResetDownloading', 'Reiniciant la baixada'],
    ['DiskNew', 'Creant el disc'],
    ['DeletingDomainDisk', 'Esborrant el disc'],
    ['DiskDeleted', 'Disc esborrat'],
    ['deleted', 'Esborrat']
  ])('translates "%s" to Catalan', (status, expected) => {
    expect(desktopStatusLabel(status, makeI18n('ca-ES'))).toBe(expected)
  })

  it.each(['NotARealStatus', undefined])('falls back to the unknown text for %s', (status) => {
    expect(desktopStatusLabel(status, makeI18n('ca-ES'))).toBe('Temporalment no disponible')
  })
})

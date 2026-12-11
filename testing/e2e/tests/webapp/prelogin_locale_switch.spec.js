// Pre-login language selector (Vue 3 LocaleSwitch without `save`).
//
// The selector on the anonymous /login and /maintenance screens applies the
// chosen language locally (i18n <html lang> + localStorage.language) and must
// NOT call the save-language API — unlike the profile selector, which carries
// `save` and does call it. The profile case is the positive control that keeps
// the "no save before login" assertions from being vacuous (the same request
// matcher fires there and not on the pre-login screens).
//
// Language-independent: the target language is chosen relative to the current
// <html lang>, never a fixed one; option labels are language names (English,
// Català…), which are not translated.

import { test, expect } from '../../fixtures/apiv4/index.js'
import { maintenanceStatus, updateMaintenance } from '../../src/gen/apiv4/sdk.gen'

const SET_LANG = '/api/v4/item/user/set-lang'
const pathOf = (u) => new URL(u).pathname

// The LocaleSwitch trigger is a combobox whose label is the current language
// name; other comboboxes on a page never carry a language name.
const LANGUAGE_NAMES = /^(English|Català|Euskara|Español|Français|Deutsch|Polski)$/

function countSetLang(page) {
  const seen = { count: 0 }
  page.on('request', (req) => {
    if (pathOf(req.url()) === SET_LANG && req.request().method() === 'PUT') seen.count += 1
  })
  return seen
}

const languageCombo = (page) =>
  page.getByRole('combobox').filter({ hasText: LANGUAGE_NAMES }).first()

// Opens the language combobox and clicks the option whose locale differs from
// the current <html lang>. Returns the expected resulting locale code.
async function pickOtherLanguage(page, combo) {
  const current = await page.evaluate(() => document.documentElement.getAttribute('lang'))
  const other = (current || '').startsWith('ca')
    ? { name: 'Español', code: 'es-ES' }
    : { name: 'Català', code: 'ca-ES' }

  await combo.click()
  const option = page.getByRole('option', { name: other.name, exact: true })
  await expect(option).toBeVisible({ timeout: 10000 })
  await option.click()
  return { current, expected: other.code }
}

// Picks a different language on an anonymous pre-login screen and asserts the
// change is applied locally and never saved to the API.
async function expectLocalApplyWithoutSave(page) {
  const combo = languageCombo(page)
  await expect(combo).toBeVisible({ timeout: 15000 })

  const { current, expected } = await pickOtherLanguage(page, combo)
  expect(expected).not.toBe(current)

  await expect
    .poll(() => page.evaluate(() => document.documentElement.getAttribute('lang')), {
      timeout: 10000,
    })
    .toBe(expected)
  await expect
    .poll(() => page.evaluate(() => localStorage.getItem('language')), { timeout: 10000 })
    .toBe(expected)
}

test.describe('Vue 3 pre-login language selector', () => {
  test('login screen applies the chosen language locally and does not save it', async ({
    browser,
  }) => {
    const context = await browser.newContext({ ignoreHTTPSErrors: true })
    const page = await context.newPage()
    const saves = countSetLang(page)
    try {
      await page.goto('/login/all/default')
      await expectLocalApplyWithoutSave(page)
      // The handler runs synchronously on pick, so by the time the language is
      // applied any save would already have been issued.
      expect(saves.count).toBe(0)
    } finally {
      await context.close()
    }
  })

  test('maintenance screen applies the chosen language locally and does not save it', async ({
    browser,
    apiv4Admin,
  }) => {
    const enabled = await updateMaintenance({ client: apiv4Admin, body: { enabled: true } })
    expect(enabled.response.status).toBeLessThan(400)

    const context = await browser.newContext({ ignoreHTTPSErrors: true })
    const page = await context.newPage()
    const saves = countSetLang(page)
    try {
      await page.goto('/maintenance')
      await expectLocalApplyWithoutSave(page)
      expect(saves.count).toBe(0)
    } finally {
      await context.close()
      await updateMaintenance({ client: apiv4Admin, body: { enabled: false } })
      const status = await maintenanceStatus({ client: apiv4Admin })
      expect(status.data?.enabled).toBe(false)
    }
  })

  test('profile screen does save the chosen language (positive control)', async ({
    userE2EPage: page,
  }) => {
    const putResp = page.waitForResponse(
      (r) => pathOf(r.url()) === SET_LANG && r.request().method() === 'PUT',
      { timeout: 15000 },
    )

    await page.goto('/frontend/profile')
    const combo = languageCombo(page)
    await expect(combo).toBeVisible({ timeout: 15000 })

    await pickOtherLanguage(page, combo)

    expect((await putResp).status()).toBeLessThan(400)
  })
})

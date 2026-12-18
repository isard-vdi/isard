// Register-code redemption through a real LDAP login, with auto-register off for the test.

import { test, expect } from '../../fixtures/apiv4/index.js'

const REGISTER_API = '/api/v4/item/user/register'
const LDAP_PROVIDER_API = '/api/v4/admin/item/authentication/provider/ldap'
// A retry must not find the user it registered on the previous attempt.
const LDAP_USERS = ['ldap_hermes', 'ldap_amy', 'ldap_zoidberg']

// The authentication service rereads its configuration once a minute.
const AUTH_CONFIG_RELOAD_MS = 65000

async function setLdapAutoRegister(adminPage, provider, autoRegister) {
  const response = await adminPage.request.put(LDAP_PROVIDER_API, {
    data: {
      enabled: provider.enabled,
      ldap_config: { ...provider.ldap_config, auto_register: autoRegister },
    },
  })
  expect(response.status()).toBe(204)
}

async function submitCode(page, code) {
  await page.locator('input[name="code"]').fill(code)
  const response = page.waitForResponse((r) => r.url().includes(REGISTER_API))
  await page.locator('button[type="submit"]').click()
  return response
}

test.describe('Register with a code', () => {
  test('a code of another category fails like an unknown one, and a valid code registers', async ({
    authenticatedPage: adminPage,
    browser,
    users,
    categories,
    groups,
    loginHelpers,
  }, testInfo) => {
    test.setTimeout(AUTH_CONFIG_RELOAD_MS + 90000)
    const original = await (await adminPage.request.get(LDAP_PROVIDER_API)).json()
    await setLdapAutoRegister(adminPage, original, false)
    await adminPage.waitForTimeout(AUTH_CONFIG_RELOAD_MS)
    const context = await browser.newContext({ ignoreHTTPSErrors: true })
    const page = await context.newPage()
    try {
      const ldapUser = users[LDAP_USERS[testInfo.retry % LDAP_USERS.length]]
      await loginHelpers.goToLoginForCategory(page, ldapUser.category, categories)
      await loginHelpers.fillLoginForm(page, ldapUser)
      await expect(page).toHaveURL(/register/, { timeout: 20000 })
      const alert = page.locator('[role="alert"]')

      const otherCategory = await submitCode(page, groups.saml_another_advanced.code)
      expect(otherCategory.status()).toBe(404)
      const otherCategoryBody = await otherCategory.json()
      await expect(alert).toBeVisible({ timeout: 5000 })
      const otherCategoryMessage = await alert.innerText()

      const unknown = await submitCode(page, 'zz9zz9')
      expect(unknown.status()).toBe(404)
      expect(await unknown.json()).toEqual(otherCategoryBody)
      expect(JSON.stringify(otherCategoryBody)).not.toContain(groups.saml_another_advanced.code)
      await expect(alert).toHaveText(otherCategoryMessage)

      // Hold the answer back: clicks while it is in flight must not resend.
      let requests = 0
      page.on('request', (request) => {
        if (request.url().includes(REGISTER_API)) requests += 1
      })
      await page.route(`**${REGISTER_API}`, async (route) => {
        await new Promise((resolve) => setTimeout(resolve, 1500))
        await route.continue()
      })
      await page.locator('input[name="code"]').fill('zz9zz8')
      const submit = page.locator('button[type="submit"]')
      await submit.click()
      for (let i = 0; i < 4; i++) {
        await submit.click({ force: true, timeout: 1000 }).catch(() => {})
      }
      await page.waitForResponse((r) => r.url().includes(REGISTER_API))
      expect(requests).toBe(1)
      await page.unroute(`**${REGISTER_API}`)

      await submitCode(page, groups.default_user.code)
      await expect(page).toHaveURL(/desktops/, { timeout: 20000 })
    } finally {
      await context.close()
      await setLdapAutoRegister(adminPage, original, original.ldap_config.auto_register)
    }
  })
})

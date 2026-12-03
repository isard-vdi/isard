import { test, expect } from '../../fixtures'

test.describe('Login', () => {
  test('1. Successful login with correct username and password', async ({
    page,
    context,
    account
  }) => {
    await page.goto('/login')
    await expect(page).toHaveTitle('IsardVDI - Login')
    await expect(page.getByRole('heading', { name: 'Login' })).toBeVisible()

    await page.getByText('Select a category').click()
    await page.getByRole('option', { name: 'Default' }).click()

    await page.getByRole('textbox', { name: 'Username' }).fill(account.username)
    await page.getByRole('textbox', { name: 'Password' }).fill(account.password)

    const loginResponse = page.waitForResponse(/\/authentication\/login/)
    await page.getByRole('button', { name: 'Login', exact: true }).click()
    expect((await loginResponse).status()).toBe(200)

    await expect(page).toHaveURL(/\/frontend\/desktops$/)
    await expect(page).toHaveTitle('IsardVDI - Desktops')
    await expect(page.getByRole('heading', { name: 'Desktops' })).toBeVisible()

    const cookieNames = (await context.cookies()).map((cookie) => cookie.name)
    expect(cookieNames).toContain('isardvdi_session')
    expect(cookieNames).toContain('authorization')
  })
})

import { test, expect } from '../../fixtures'

test.describe('Login', () => {
  test('2. Wrong password shows an error and creates no session', async ({
    page,
    context,
    account
  }) => {
    await page.goto('/login')
    await expect(page.getByRole('heading', { name: 'Login' })).toBeVisible()

    await page.getByText('Select a category').click()
    await page.getByRole('option', { name: 'Default' }).click()

    await page.getByRole('textbox', { name: 'Username' }).fill(account.username)
    await page.getByRole('textbox', { name: 'Password' }).fill('WrongPass1!')

    const loginResponse = page.waitForResponse(/\/authentication\/login/)
    await page.getByRole('button', { name: 'Login', exact: true }).click()
    expect((await loginResponse).status()).toBe(401)

    await expect(
      page.getByRole('alert').filter({ hasText: 'Incorrect user or password' })
    ).toBeVisible()
    await expect(page).toHaveURL(/\/login$/)
    await expect(page.getByRole('heading', { name: 'Desktops' })).toBeHidden()

    const cookieNames = (await context.cookies()).map((cookie) => cookie.name)
    expect(cookieNames).not.toContain('isardvdi_session')
    expect(cookieNames).not.toContain('authorization')
  })
})

import { test, expect } from '../../fixtures'

test.describe('Login', () => {
  test('3. Unauthenticated access to /frontend/desktops redirects to /login', async ({
    page,
    context
  }) => {
    await page.goto('/frontend/desktops')
    await expect(page).toHaveURL(/\/login$/)

    await expect(page.getByRole('heading', { name: 'Login' })).toBeVisible()
    await expect(page.getByRole('textbox', { name: 'Username' })).toBeVisible()
    await expect(page.getByRole('textbox', { name: 'Password' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Desktops' })).toBeHidden()

    const cookieNames = (await context.cookies()).map((cookie) => cookie.name)
    expect(cookieNames).not.toContain('isardvdi_session')
    expect(cookieNames).not.toContain('authorization')
  })
})

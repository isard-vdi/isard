import { test, expect } from '../../fixtures'

test.describe('Login', () => {
  test('4. Empty form submit shows required-field validation and sends no login request', async ({
    page,
    context
  }) => {
    const loginRequests: string[] = []
    page.on('request', (request) => {
      if (/\/authentication\/login/.test(request.url())) {
        loginRequests.push(request.url())
      }
    })

    await page.goto('/login')
    await expect(page.getByRole('heading', { name: 'Login' })).toBeVisible()
    expect(loginRequests).toHaveLength(0)

    await page.getByRole('button', { name: 'Login', exact: true }).click()

    await expect(page.getByRole('textbox', { name: 'Username' })).toHaveAttribute(
      'aria-invalid',
      'true'
    )
    await expect(page.getByRole('textbox', { name: 'Password' })).toHaveAttribute(
      'aria-invalid',
      'true'
    )
    await expect(page.getByRole('alert').filter({ hasText: 'This field is required' })).toHaveCount(
      2
    )

    expect(loginRequests).toHaveLength(0)
    await expect(page).toHaveURL(/\/login$/)

    const cookieNames = (await context.cookies()).map((cookie) => cookie.name)
    expect(cookieNames).not.toContain('isardvdi_session')
    expect(cookieNames).not.toContain('authorization')
  })
})

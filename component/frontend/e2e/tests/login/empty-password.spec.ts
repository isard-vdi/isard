import { test, expect } from '../../fixtures'

test.describe('Login', () => {
  test('5. Only the password empty shows validation on the password field only', async ({
    page,
    account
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

    await page.getByText('Select a category').click()
    await page.getByRole('option', { name: 'Default' }).click()
    await page.getByRole('textbox', { name: 'Username' }).fill(account.username)

    await page.getByRole('button', { name: 'Login', exact: true }).click()

    await expect(page.getByRole('textbox', { name: 'Password' })).toHaveAttribute(
      'aria-invalid',
      'true'
    )
    await expect(page.getByRole('textbox', { name: 'Username' })).not.toHaveAttribute(
      'aria-invalid',
      'true'
    )
    await expect(page.getByRole('alert').filter({ hasText: 'This field is required' })).toHaveCount(
      1
    )

    expect(loginRequests).toHaveLength(0)
    await expect(page).toHaveURL(/\/login$/)
  })
})

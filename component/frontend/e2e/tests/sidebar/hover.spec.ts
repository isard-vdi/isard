// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'

test.describe('Sidebar: collapsed sub-items', () => {
  test('1. Hovering a collapsed item shows its sub-items and leaving hides them', async ({
    page,
    context,
    sessionAs,
    signIn,
    baseURL
  }) => {
    const admin = await sessionAs('admin')
    await signIn(admin)
    await context.addCookies([{ name: 'sidebar_state', value: 'false', url: baseURL! }])
    await page.goto('/frontend/desktops')

    const bookings = page.getByRole('button', { name: 'Bookings', exact: true })
    await bookings.hover()
    const planning = page.getByRole('menuitem', { name: 'Planning' })
    await expect(planning).toBeVisible()
    await page.waitForTimeout(1_000)
    await expect(page.getByRole('tooltip')).toHaveCount(0)

    await planning.hover()
    await expect(planning).toBeVisible()

    await page.mouse.move(700, 400)
    await expect(planning).toBeHidden()
  })
})

import { test, expect } from '../fixtures'

// The setup the test agents (planner, generator, healer) start from: a signed-in session of the
// worker's account on the new frontend.
test('seed: a signed-in user reaches the desktops list', async ({ page, sessionAs, signIn }) => {
  const user = await sessionAs('user')
  await signIn(user)
  await page.goto('/frontend/desktops')
  await expect(page).toHaveURL(/\/frontend\/desktops/)
})

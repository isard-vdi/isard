import { expect, type Locator, type Page } from '@playwright/test'
import type { ApiSession } from '../../fixtures/api'
import type { BookingWorld } from '../../fixtures/bookings'
import { getDesktopDetails } from '../../../src/gen/oas/apiv4/sdk.gen'

export interface SeededDesktop {
  id: string
  name: string
}

/** A desktop of the owner that can be deleted: the menu offers it only once it is stopped. */
export async function stoppedDesktop(
  world: BookingWorld,
  owner: ApiSession
): Promise<SeededDesktop> {
  const id = await world.desktop(owner, 'delete')
  let name = ''
  await expect
    .poll(
      async () => {
        const { data } = await getDesktopDetails({ client: owner.sdk, path: { desktop_id: id } })
        name = data?.name ?? ''
        return data?.status
      },
      { timeout: 60_000 }
    )
    .toBe('Stopped')
  return { id, name }
}

/** Stubs the administration default. It is answered once `release` resolves. */
export async function stubRecycleBin(
  page: Page,
  defaultDelete: boolean,
  release: Promise<void> = Promise.resolve()
): Promise<void> {
  await page.route('**/api/v4/item/recycle-bin/get-default-delete-config', async (route) => {
    await release
    // Not `json`: Playwright sends an empty body for a false one.
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(defaultDelete) })
  })
  await page.route('**/api/v4/item/recycle-bin/get-user-cutoff-time', (route) =>
    route.fulfill({ json: { recycle_bin_cutoff_time: 24, recycle_bin_cuttoff_time: 24 } })
  )
}

/** Keeps the deletes of the page from reaching the API, and collects their URLs. */
export async function stubDelete(page: Page): Promise<URL[]> {
  const sent: URL[] = []
  await page.route('**/api/v4/item/desktop/*', async (route) => {
    if (route.request().method() !== 'DELETE') return route.fallback()
    sent.push(new URL(route.request().url()))
    await route.fulfill({ json: {} })
  })
  return sent
}

/** Opens the list as a table, whose row menu has an accessible name, showing only the desktop. */
export async function openDesktops(
  page: Page,
  owner: ApiSession,
  desktop: SeededDesktop
): Promise<void> {
  await page.addInitScript(
    (key) => sessionStorage.setItem(key, 'table'),
    `desktops-view-mode:${owner.userId}`
  )
  await page.goto('/frontend/desktops')
  await page.getByRole('textbox', { name: 'Search desktops' }).fill(desktop.name)
  await expect(page.getByRole('button', { name: 'More actions' })).toHaveCount(1)
}

export async function openDeleteModal(page: Page, desktop: SeededDesktop): Promise<Locator> {
  await page.getByRole('button', { name: 'More actions' }).click()
  await page.getByRole('menuitem', { name: 'Delete', exact: true }).click()
  const modal = page.getByRole('alertdialog', { name: desktop.name })
  await expect(modal).toBeVisible()
  return modal
}

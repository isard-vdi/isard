// spec: specs/desktop-delete.md
// seed: tests/seed.spec.ts

import { test, expect } from '../../fixtures'
import {
  openDeleteModal,
  openDesktops,
  stoppedDesktop,
  stubDelete,
  stubRecycleBin
} from './helpers'

test.describe('Delete a desktop: recycle bin default', () => {
  // Creating the desktop can take most of the default timeout on a loaded stack.
  test.describe.configure({ timeout: 120_000 })

  test('1. With the recycle bin as default, the first delete starts ticked and is not permanent', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const desktop = await stoppedDesktop(world, owner)
    await stubRecycleBin(page, true)
    const sent = await stubDelete(page)

    await signIn(owner)
    await openDesktops(page, owner, desktop)
    const modal = await openDeleteModal(page, desktop)
    await expect(modal.getByRole('checkbox')).toBeChecked()
    await expect(modal.getByRole('button', { name: 'Delete Permanently' })).toHaveCount(0)
    await modal.getByRole('button', { name: 'Send to Recycle Bin' }).click()

    await expect(modal).toBeHidden()
    expect(sent).toHaveLength(1)
    expect(sent[0]?.pathname).toBe(`/api/v4/item/desktop/${desktop.id}`)
    expect(sent[0]?.searchParams.get('permanent')).toBe('false')
  })

  test('2. A default that arrives with the modal open is applied, and the delete waits for it', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const desktop = await stoppedDesktop(world, owner)
    let release!: () => void
    // Off, unlike the checkbox before the answer, so that applying it shows.
    await stubRecycleBin(page, false, new Promise((resolve) => (release = resolve)))

    await signIn(owner)
    await openDesktops(page, owner, desktop)
    const modal = await openDeleteModal(page, desktop)
    await expect(
      modal.getByRole('button', { name: /Send to Recycle Bin|Delete Permanently/ })
    ).toBeDisabled()

    release()
    await expect(modal.getByRole('checkbox')).not.toBeChecked()
    await expect(modal.getByRole('button', { name: 'Delete Permanently' })).toBeEnabled()
  })

  test('3. With the recycle bin off by default, the first delete starts unticked and permanent', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const desktop = await stoppedDesktop(world, owner)
    await stubRecycleBin(page, false)

    await signIn(owner)
    await openDesktops(page, owner, desktop)
    const modal = await openDeleteModal(page, desktop)
    await expect(modal.getByRole('checkbox')).not.toBeChecked()
    await expect(modal.getByRole('button', { name: 'Delete Permanently' })).toBeEnabled()
  })

  test('4. Unticking the checkbox and cancelling does not carry over to the next delete', async ({
    page,
    world,
    sessionAs,
    signIn
  }) => {
    const owner = await sessionAs('advanced')
    const desktop = await stoppedDesktop(world, owner)
    await stubRecycleBin(page, true)

    await signIn(owner)
    await openDesktops(page, owner, desktop)
    const modal = await openDeleteModal(page, desktop)
    // Ticked first, so that the untick is the user's and not the initial state.
    await expect(modal.getByRole('checkbox')).toBeChecked()
    await modal.getByRole('checkbox').click()
    await expect(modal.getByRole('button', { name: 'Delete Permanently' })).toBeVisible()
    await modal.getByRole('button', { name: 'Cancel' }).click()
    await expect(modal).toBeHidden()

    await openDeleteModal(page, desktop)
    await expect(modal.getByRole('checkbox')).toBeChecked()
    await expect(modal.getByRole('button', { name: 'Send to Recycle Bin' })).toBeVisible()
  })
})

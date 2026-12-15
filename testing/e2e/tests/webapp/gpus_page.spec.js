// The GPU admin panel lives on its own page, reachable from the sidebar, and no longer on Hypervisors.

import { test, expect } from '../../fixtures/apiv4/index.js'

const GPUS_URL = '/isard-admin/admin/gpus'
const HYPERVISORS_URL = '/isard-admin/admin/hypervisors'
const GPUS_LIST = '/api/v4/items/reservables/gpus'
const GPU_PROFILES = '/api/v4/items/reservables/profiles/gpus'
// gpus.json seed: the A16 card every e2e stack carries.
const SEED_GPU = 'e2e8b73f-b989-47b4-9864-9e0da97f7b21'
const GPU_MODALS = [
  '#modalAddGpu',
  '#modalEditGpu',
  '#modalDeleteGPU',
  '#modalForcedProfile',
  '#modalGpuDesktops',
]

function collectPageErrors(page) {
  const errors = []
  page.on('pageerror', (e) => errors.push(String(e)))
  return errors
}

function isGpuListGet(r) {
  const req = typeof r.request === 'function' ? r.request() : r
  return new URL(r.url()).pathname === GPUS_LIST && req.method() === 'GET'
}

test.describe('Admin GPUs page', () => {
  // On main: there is no GPUs entry in the Infrastructure menu.
  test('S0a: the sidebar GPUs entry opens the GPUs page', async ({
    authenticatedPage: page,
  }) => {
    await page.goto(HYPERVISORS_URL)
    const link = page.locator(`#sidebar-menu a[href="${GPUS_URL}"]`)
    await expect(link).toHaveCount(1)
    await expect(link).toHaveText(/^\s*GPUs\s*$/)
    // Gentelella only auto-expands the group of the current page.
    if (!(await link.isVisible())) {
      await page
        .locator('#sidebar-menu li', {
          has: page.locator(`> ul.child_menu > li > a[href="${GPUS_URL}"]`),
        })
        .locator('> a')
        .click()
    }
    await expect(link).toBeVisible()
    await link.click()

    await expect(page).toHaveURL(/\/isard-admin\/admin\/gpus$/)
    await expect(page.locator('#table-gpus thead th')).toHaveText([
      '',
      'Name',
      'Description',
      'Physical Dev',
      'Active Profile',
      'Plans',
      'Desktops started',
      'Brand',
      'Model',
      'Architecture',
      'Memory',
      'Action',
    ])
  })

  // On main: /isard-admin/admin/gpus is a 404, no table nor modals.
  test('S0b: the GPUs page loads its datatable and modals without errors', async ({
    authenticatedPage: page,
  }) => {
    const pageErrors = collectPageErrors(page)
    const listResp = page.waitForResponse(isGpuListGet, { timeout: 20000 })

    const nav = await page.goto(GPUS_URL)
    expect(nav.status(), `GET ${GPUS_URL}`).toBeLessThan(400)

    const resp = await listResp
    const body = await resp.json()
    expect(resp.status(), `GET ${GPUS_LIST}: ${JSON.stringify(body).slice(0, 200)}`).toBe(200)
    expect(Array.isArray(body.items), `items not an array: ${JSON.stringify(body).slice(0, 200)}`).toBe(
      true,
    )
    expect(body.items.map((g) => g.id)).toContain(SEED_GPU)

    await expect(page.locator(`#table-gpus tbody tr[id="${SEED_GPU}"]`)).toBeVisible({
      timeout: 15000,
    })
    for (const modal of GPU_MODALS) {
      await expect(page.locator(modal), `${modal} on the GPUs page`).toHaveCount(1)
    }

    const profilesResp = page.waitForResponse(
      (r) => new URL(r.url()).pathname === GPU_PROFILES && r.request().method() === 'GET',
      { timeout: 15000 },
    )
    await page.locator('.btn-new-gpu[data-panel="gpus"]').first().click()
    await expect(page.locator('#modalAddGpu')).toBeVisible()
    const pr = await profilesResp
    expect(pr.status(), `GET ${GPU_PROFILES}: ${(await pr.text()).slice(0, 200)}`).toBe(200)

    expect(pageErrors, `uncaught JS errors: ${pageErrors.join(' | ')}`).toEqual([])
  })

  // On main: #table-gpus and #modalAddGpu are on Hypervisors and fetch the GPU list.
  test('S0c: the Hypervisors page no longer carries the GPU panel', async ({
    authenticatedPage: page,
  }) => {
    const pageErrors = collectPageErrors(page)
    const gpuRequests = []
    page.on('request', (r) => {
      if (isGpuListGet(r)) gpuRequests.push(r.url())
    })

    await page.goto(HYPERVISORS_URL)
    // the GPU list request (on main) fires in the same ready handler run as this table
    await expect(page.locator('#hypervisors_wrapper')).toBeVisible({ timeout: 20000 })

    await expect(page.locator('#table-gpus')).toHaveCount(0)
    await expect(page.locator('#modalAddGpu')).toHaveCount(0)
    await expect(
      page.locator('script[src*="hypervisors_gpus.js"], script[src*="/admin/js/gpus.js"]'),
    ).toHaveCount(0)
    expect(gpuRequests, `GPU list requested from Hypervisors: ${gpuRequests.join(', ')}`).toEqual([])
    expect(pageErrors, `uncaught JS errors: ${pageErrors.join(' | ')}`).toEqual([])
  })
})

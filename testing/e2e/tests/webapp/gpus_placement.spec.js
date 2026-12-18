// Mirrors Scenario 14 of testing/e2e/specs/webapp/gpus.md.

import { test, expect, apiv4ClientForPage, unwrap } from '../../fixtures/apiv4/index.js'
import {
  addReservableItem,
  deleteReservableItem,
  enableReservableSubitem,
  getReservableItems,
  listProfiles,
  listReservableSubitems,
} from '../../src/gen/apiv4/sdk.gen'

const BOOKABLES_URL = '/api/v4/items/bookables/gpus'
const putUrl = (id) => `/api/v4/admin/reservables/vgpu/${encodeURIComponent(id)}/placement`

async function listGpus(client) {
  const body = await unwrap(
    getReservableItems({ client, path: { reservable_type: 'gpus' } }),
  ).catch(() => null)
  return body?.items ?? []
}

async function listAvailableProfiles(client) {
  const data = await unwrap(
    listProfiles({ client, path: { reservable_type: 'gpus' } }),
  ).catch(() => [])
  return Array.isArray(data) ? data : []
}

async function getGpuProfiles(client, gpuId) {
  const data = await unwrap(
    listReservableSubitems({ client, path: { reservable_type: 'gpus', item_id: gpuId } }),
  ).catch(() => [])
  return Array.isArray(data) ? data : []
}

async function createGpuViaApi(client, name, bookable) {
  const body = await unwrap(
    addReservableItem({
      client,
      path: { reservable_type: 'gpus' },
      body: { name, description: 'placement e2e', reservable_type: 'gpus', bookable },
    }),
  )
  if (!body?.id) throw new Error(`createGpuViaApi: no id for "${name}": ${JSON.stringify(body)}`)
  return body.id
}

async function setProfileEnabled(client, gpuId, profileId, enabled) {
  const result = await enableReservableSubitem({
    client,
    path: { reservable_type: 'gpus', item_id: gpuId, subitem_id: profileId },
    body: { enabled },
  })
  if (result.error !== undefined && result.data === undefined) {
    throw new Error(
      `enable ${gpuId}/${profileId}=${enabled}: ${result.response?.status} ${JSON.stringify(result.error)}`,
    )
  }
}

async function readPlacement(client, gpuId, reservableId) {
  const base = reservableId.split('~')[0]
  const profiles = await getGpuProfiles(client, gpuId)
  return ((profiles.find((p) => p.id === base) || {}).placements || {})[reservableId]
}

async function bookablePlacement(page, reservableId) {
  const resp = await page.request.get(BOOKABLES_URL)
  expect(resp.status()).toBe(200)
  return ((await resp.json()).find((row) => row.id === reservableId) || {}).placement
}

async function gotoGpus(page) {
  await page.goto('/isard-admin/admin/gpus')
  await page
    .locator('#table-gpus tbody tr:not(.dataTables_empty)')
    .first()
    .waitFor({ state: 'visible', timeout: 20000 })
  await page.evaluate(() => {
    // eslint-disable-next-line no-undef
    $('#table-gpus').DataTable().page.len(-1).draw(false)
  })
}

async function expandGpuRow(page, gpuId) {
  await page.locator(`#table-gpus tbody tr[id="${gpuId}"] td.details-control button`).first().click()
  const child = page.locator(`[id="cl${gpuId}"]`)
  await child.locator('tbody tr:not(.dataTables_empty)').first().waitFor({ state: 'visible', timeout: 10000 })
  return child
}

test.describe('Admin GPUs — vGPU placement in the card details', () => {
  let gpuIds
  let reservableId

  test.beforeAll(async ({ authenticatedContext }, workerInfo) => {
    const page = await authenticatedContext.newPage()
    try {
      const client = apiv4ClientForPage(page)
      const prefix = `e2e-place-${workerInfo.workerIndex}-`
      for (const gpu of await listGpus(client)) {
        if (typeof gpu.name !== 'string' || !gpu.name.startsWith(prefix)) continue
        for (const p of gpu.profiles_enabled || []) {
          await setProfileEnabled(client, gpu.id, p, false).catch(() => {})
        }
        await deleteReservableItem({ client, path: { reservable_type: 'gpus', item_id: gpu.id } }).catch(() => {})
      }
    } finally {
      await page.close()
    }
  })

  test.beforeEach(async ({ apiv4Admin }, testInfo) => {
    gpuIds = []
    const catalog = await listAvailableProfiles(apiv4Admin)
    test.skip(catalog.length === 0, 'no GPU profiles available in the dev DB')
    const stamp = `${testInfo.workerIndex}-${Date.now()}`
    for (const suffix of ['a', 'b']) {
      gpuIds.push(await createGpuViaApi(apiv4Admin, `e2e-place-${stamp}-${suffix}`, catalog[0].id))
    }
    const profile = (await getGpuProfiles(apiv4Admin, gpuIds[0])).find(
      (p) => p.profile !== 'passthrough',
    )
    test.skip(!profile, 'the GPU model offers no vGPU profile')
    reservableId = `${profile.id}~p${testInfo.workerIndex}${Date.now() % 1e8}`
  })

  test.afterEach(async ({ apiv4Admin }) => {
    for (const gpuId of gpuIds) {
      await setProfileEnabled(apiv4Admin, gpuId, reservableId, false).catch(() => {})
      await deleteReservableItem({
        client: apiv4Admin,
        path: { reservable_type: 'gpus', item_id: gpuId },
      }).catch(() => {})
    }
  })

  test('S14a: a single card sets the mode, which persists and shows in Bookables', async ({
    authenticatedPage: page,
    apiv4Admin,
  }) => {
    await setProfileEnabled(apiv4Admin, gpuIds[0], reservableId, true)
    await gotoGpus(page)
    const child = await expandGpuRow(page, gpuIds[0])

    const select = child.locator(`select.vgpu-placement-select[data-id="${reservableId}"]`)
    await expect(select).toHaveCount(1)
    await expect(select).toHaveValue('pack')
    expect((await select.locator('option').evaluateAll((o) => o.map((e) => e.value))).sort()).toEqual([
      'pack',
      'round_robin',
      'spread',
    ])
    await expect(select).toHaveAttribute('title', /every card that enables this profile\/variant.*within each hypervisor/)
    await expect(child.locator('select.vgpu-placement-select')).toHaveCount(1)
    await expect(child.locator('.vgpu-placement-shared')).toHaveCount(0)

    const put = page.waitForResponse(
      (r) => r.url().endsWith(putUrl(reservableId)) && r.request().method() === 'PUT',
      { timeout: 15000 },
    )
    await select.selectOption('spread')
    expect((await put).status()).toBe(204)
    await expect(page.locator('.ui-pnotify-title', { hasText: /placement updated/i })).toBeVisible({
      timeout: 10000,
    })

    expect(await readPlacement(apiv4Admin, gpuIds[0], reservableId)).toBe('spread')
    expect(await bookablePlacement(page, reservableId)).toBe('spread')

    await gotoGpus(page)
    const reopened = await expandGpuRow(page, gpuIds[0])
    await expect(reopened.locator(`select.vgpu-placement-select[data-id="${reservableId}"]`)).toHaveValue('spread')

    await page.goto('/isard-admin/admin/domains/render/Bookables')
    await expect(page.locator(`#reservables_vgpus tbody tr[id="${reservableId}"] .vgpu-placement`)).toHaveText(
      'spread',
      { timeout: 15000 },
    )
  })

  test('S14b: two cards of the same profile share one mode', async ({
    authenticatedPage: page,
    apiv4Admin,
  }) => {
    for (const gpuId of gpuIds) await setProfileEnabled(apiv4Admin, gpuId, reservableId, true)
    await gotoGpus(page)
    const first = await expandGpuRow(page, gpuIds[0])
    const second = await expandGpuRow(page, gpuIds[1])
    const selectA = first.locator(`select.vgpu-placement-select[data-id="${reservableId}"]`)
    const selectB = second.locator(`select.vgpu-placement-select[data-id="${reservableId}"]`)
    await expect(first.locator('.vgpu-placement-shared')).toHaveText(/shared by 2 cards/)
    await expect(second.locator('.vgpu-placement-shared')).toHaveText(/shared by 2 cards/)

    const put = page.waitForResponse(
      (r) => r.url().endsWith(putUrl(reservableId)) && r.request().method() === 'PUT',
      { timeout: 15000 },
    )
    await selectA.selectOption('round_robin')
    expect((await put).status()).toBe(204)
    await expect(page.locator('.ui-pnotify-text', { hasText: /on its 2 cards/ })).toBeVisible({ timeout: 10000 })
    await expect(selectB).toHaveValue('round_robin')

    for (const gpuId of gpuIds) {
      expect(await readPlacement(apiv4Admin, gpuId, reservableId)).toBe('round_robin')
    }
  })

  test('S14c: a refused change puts the previous mode back', async ({
    authenticatedPage: page,
    apiv4Admin,
  }) => {
    await setProfileEnabled(apiv4Admin, gpuIds[0], reservableId, true)
    await gotoGpus(page)
    const child = await expandGpuRow(page, gpuIds[0])
    const select = child.locator(`select.vgpu-placement-select[data-id="${reservableId}"]`)

    await page.route('**/api/v4/admin/reservables/vgpu/*/placement', (route) =>
      route.fulfill({ status: 500, contentType: 'application/json', body: '{"description":"refused"}' }),
    )
    await select.selectOption('spread')
    await expect(page.locator('.ui-pnotify-title', { hasText: /error updating placement/i })).toBeVisible({
      timeout: 10000,
    })
    await expect(select).toHaveValue('pack')
    expect(await readPlacement(apiv4Admin, gpuIds[0], reservableId)).toBe('pack')
  })
})

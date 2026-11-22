// Vue 2 — the start-now modal must not fire two now-bookings on a fast double
// click. Contract: specs/vue2/start-now-double-click.md.
import {
  test,
  expect,
  createDesktopAndTrack,
  cleanupTrackedResources,
  getFirstAllowedTemplate,
  waitForDesktopStopped,
  unwrap,
} from '../../fixtures/apiv4/index.js'
import { getBookingDesktop, deleteBookingEvent } from '../../src/gen/apiv4/sdk.gen'

const STARTNOW_VGPU = 'NVIDIA-T4-STARTNOW'
const EVENT_POST_RE = /\/item\/booking\/event$/
const MAX_BOOKING_RE = /\/item\/booking\/max-booking-date\//

async function dropBookings(client, id) {
  const now = Date.now()
  const events =
    (await unwrap(
      getBookingDesktop({
        client,
        path: { item_id: id },
        query: {
          startDate: new Date(now - 864e5).toISOString(),
          endDate: new Date(now + 864e5).toISOString(),
          returnType: 'all',
        },
      }),
    ).catch(() => [])) || []
  for (const e of events) {
    await unwrap(deleteBookingEvent({ client, path: { booking_id: e.id } })).catch(() => {})
  }
}

test.describe('Vue 2 start-now double submit', () => {
  test.describe.configure({ mode: 'serial' })

  test.afterEach(async ({ apiv4User: apiv4 }, testInfo) => {
    await cleanupTrackedResources(apiv4, testInfo)
  })

  test('SN-11 a double click on Start books once, not twice', async ({
    userE2EPage: page,
    apiv4User: apiv4,
  }, testInfo) => {
    test.setTimeout(180000)
    const tpl = (await getFirstAllowedTemplate(apiv4)).id
    const desktop = await createDesktopAndTrack(apiv4, testInfo, {
      template_id: tpl,
      name: `e2e vue2 sn11 ${testInfo.workerIndex}-${Date.now().toString(36)}`.slice(0, 50),
      description: 'e2e vue2 start-now double click',
      persistent: true,
      reservables: { vgpus: [STARTNOW_VGPU] },
    })

    let posts = 0
    page.on('request', (req) => {
      if (req.method() === 'POST' && EVENT_POST_RE.test(req.url())) posts += 1
    })

    await page.goto('/desktops')
    const card = page
      .locator('.card')
      .filter({ has: page.locator('.card-title', { hasText: desktop.name }) })
      .first()
    await expect(card).toBeVisible({ timeout: 20000 })

    const max = page.waitForResponse((r) => MAX_BOOKING_RE.test(r.url()), { timeout: 15000 })
    await card.locator('.card-button').first().click()
    await max.catch(() => null)

    const modal = page.locator('#startNowModal')
    await expect(modal).toBeVisible({ timeout: 10000 })

    // end time is required; pick the first real option so validation passes
    const sel = modal.locator('#endDate')
    const value = await sel
      .locator('option')
      .evaluateAll((opts) => opts.map((o) => o.value).find((v) => v) ?? '')
    await sel.selectOption(value)

    // one fast double click must send exactly one now-booking request
    await modal.locator('.modal-footer button').dblclick()
    await expect(modal).toBeHidden({ timeout: 10000 })
    await page.waitForTimeout(1500)
    expect(posts, 'a double click books exactly once').toBe(1)

    // the boot fails without a GPU; let it settle, then drop the now-booking
    await waitForDesktopStopped(apiv4, desktop.id, { timeoutMs: 150000 }).catch(() => {})
    await dropBookings(apiv4, desktop.id)
  })
})

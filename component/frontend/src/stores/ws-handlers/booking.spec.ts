import { QueryClient } from '@tanstack/vue-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/gen/oas/apiv4/client.gen', () => ({
  client: { getConfig: () => ({ baseUrl: 'http://test' }) }
}))

import {
  getBookingDeploymentQueryKey,
  getBookingDesktopQueryKey,
  getUserDesktopsQueryKey
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'
import { bookingEventHandlers } from './booking'
import { planningEventHandlers } from './planning'

const range = { startDate: '2026-06-15T00:00:00Z', endDate: '2026-06-22T00:00:00Z' }
const desktopKey = getBookingDesktopQueryKey({ path: { item_id: 'd1' }, query: range })
const deploymentKey = getBookingDeploymentQueryKey({ path: { item_id: 'dep1' }, query: range })
const unrelatedKey = getUserDesktopsQueryKey()

function seededClient() {
  const queryClient = new QueryClient()
  for (const key of [desktopKey, deploymentKey, unrelatedKey]) queryClient.setQueryData(key, [])
  return queryClient
}

const invalidated = (queryClient: QueryClient, key: readonly unknown[]) =>
  queryClient.getQueryState(key)?.isInvalidated

describe.each([
  [
    'bookingitem',
    bookingEventHandlers.bookingitem_add,
    bookingEventHandlers.bookingitem_update,
    bookingEventHandlers.bookingitem_delete
  ],
  [
    'plan',
    planningEventHandlers.plan_add,
    planningEventHandlers.plan_update,
    planningEventHandlers.plan_delete
  ]
])('%s ws events', (_name, add, update, remove) => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it("refresh every item's booking calendar once after a burst", () => {
    const queryClient = seededClient()
    const spy = vi.spyOn(queryClient, 'invalidateQueries')

    add(queryClient, '')
    update(queryClient, '')
    remove(queryClient, '')
    expect(spy).not.toHaveBeenCalled()

    vi.advanceTimersByTime(200)

    expect(spy).toHaveBeenCalledTimes(2)
    expect(invalidated(queryClient, desktopKey)).toBe(true)
    expect(invalidated(queryClient, deploymentKey)).toBe(true)
    expect(invalidated(queryClient, unrelatedKey)).toBe(false)
  })
})

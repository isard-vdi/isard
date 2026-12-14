import { QueryClient } from '@tanstack/vue-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/gen/oas/apiv4/client.gen', () => ({
  client: { getConfig: () => ({ baseUrl: 'http://test' }) }
}))

import {
  getBookingDeploymentQueryKey,
  getBookingDesktopQueryKey,
  getUserBookingsQueryKey,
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
    3,
    bookingEventHandlers.bookingitem_add,
    bookingEventHandlers.bookingitem_update,
    bookingEventHandlers.bookingitem_delete
  ],
  [
    'plan',
    2,
    planningEventHandlers.plan_add,
    planningEventHandlers.plan_update,
    planningEventHandlers.plan_delete
  ]
])('%s ws events', (_name, calls, add, update, remove) => {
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

    expect(spy).toHaveBeenCalledTimes(calls)
    expect(invalidated(queryClient, desktopKey)).toBe(true)
    expect(invalidated(queryClient, deploymentKey)).toBe(true)
    expect(invalidated(queryClient, unrelatedKey)).toBe(false)
  })
})

describe('bookingitem ws events and the bookings summary', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it("refresh the user's bookings summary, which a plan change does not touch", () => {
    const summaryKey = getUserBookingsQueryKey({ query: range })
    const queryClient = seededClient()
    queryClient.setQueryData(summaryKey, [])

    bookingEventHandlers.bookingitem_delete(queryClient, '')
    vi.advanceTimersByTime(200)
    expect(invalidated(queryClient, summaryKey)).toBe(true)

    queryClient.setQueryData(summaryKey, [])
    planningEventHandlers.plan_update(queryClient, '')
    vi.advanceTimersByTime(200)
    expect(invalidated(queryClient, summaryKey)).toBe(false)
  })
})

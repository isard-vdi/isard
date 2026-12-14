import { describe, expect, it } from 'vitest'
import { sidebarItemsToShow } from './navigation'

const keys = (role: Parameters<typeof sidebarItemsToShow>[0]) =>
  sidebarItemsToShow(role, 'desktops', 0).mainItems.map((item) => item.key)

describe('sidebarItemsToShow bookings', () => {
  it.each(['admin', 'manager', 'advanced', 'user'] as const)('shows bookings to %s', (role) => {
    expect(keys(role)).toContain('bookings')
  })

  it('hides bookings when the config turns them off', () => {
    const items = sidebarItemsToShow('advanced', 'desktops', 0, false).mainItems
    expect(items.map((item) => item.key)).not.toContain('bookings')
  })

  it('sends a non-admin straight to the summary route', () => {
    const item = sidebarItemsToShow('advanced', 'desktops', 0).mainItems.find(
      (i) => i.key === 'bookings'
    )
    expect(item?.route).toBe('bookings-summary')
    expect(item?.subItems).toBeUndefined()
  })
})

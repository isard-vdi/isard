import { describe, it, expect, vi, beforeEach } from 'vitest'

const getUserNotificationTriggerDisplay = vi.hoisted(() => vi.fn())

vi.mock('@/gen/oas/apiv4', () => ({
  getUserNotificationTriggerDisplay,
  NotificationTriggerEnum: { START_DESKTOP: 'start_desktop' },
  NotificationDisplayEnum: { MODAL: 'modal' }
}))

const { showStartDesktopNotifications } = await import('./start-desktop-notifications')

describe('showStartDesktopNotifications', () => {
  beforeEach(() => getUserNotificationTriggerDisplay.mockReset())

  it('opts out of the navigating interceptor', async () => {
    getUserNotificationTriggerDisplay.mockResolvedValue({ data: { notifications: [] } })

    await showStartDesktopNotifications(vi.fn())

    expect(getUserNotificationTriggerDisplay).toHaveBeenCalledWith(
      expect.objectContaining({ meta: { skipErrorNavigation: true } })
    )
  })

  it('shows what the server returned', async () => {
    const show = vi.fn()
    getUserNotificationTriggerDisplay.mockResolvedValue({
      data: { notifications: [{ id: 'n1', title: 'Careful' }] }
    })

    await showStartDesktopNotifications(show)

    expect(show).toHaveBeenCalledWith([{ id: 'n1', title: 'Careful' }])
  })

  it('shows nothing when there is nothing to show', async () => {
    const show = vi.fn()
    getUserNotificationTriggerDisplay.mockResolvedValue({ data: { notifications: [] } })

    await showStartDesktopNotifications(show)

    expect(show).not.toHaveBeenCalled()
  })

  it('stays quiet when the endpoint fails, since the desktop already started', async () => {
    const show = vi.fn()
    getUserNotificationTriggerDisplay.mockResolvedValue({
      data: undefined,
      error: { description_code: 'internal_server' }
    })

    await showStartDesktopNotifications(show)

    expect(show).not.toHaveBeenCalled()
  })
})

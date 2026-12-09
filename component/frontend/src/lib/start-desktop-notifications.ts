import { getUserNotificationTriggerDisplay } from '@/gen/oas/apiv4'
import { NotificationDisplayEnum, NotificationTriggerEnum } from '@/gen/oas/apiv4'
import type { NotificationFlatItem } from '@/gen/oas/apiv4'

export const showStartDesktopNotifications = async (
  show: (items: NotificationFlatItem[]) => void
): Promise<void> => {
  try {
    const { data } = await getUserNotificationTriggerDisplay({
      path: {
        trigger: NotificationTriggerEnum.START_DESKTOP,
        display: NotificationDisplayEnum.MODAL
      },
      meta: { skipErrorNavigation: true }
    })
    const items = data?.notifications
    if (items && items.length > 0) {
      show(items)
    }
  } catch (e) {
    console.error('Failed to fetch start_desktop notifications', e)
  }
}

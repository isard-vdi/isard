import { ref } from 'vue'

/** What can be created where, in the views with a time axis. */
export interface SchedulerTimeRules {
  /** Times where neither a click nor a drag can start. */
  isTimeDisabled?: (date: Date) => boolean
  /** Times a click would use. Giving it shows the guide, locked at any other time. */
  isTimeOffered?: (date: Date) => boolean
  /** What a click does, shown next to the time of the guide where there is room. */
  offerLabel?: string
}

/** Follows the mouse over the lanes to show its time, and whether something can start there. */
export function useTimeGuide(rules: SchedulerTimeRules) {
  const guide = ref<{ lane: string; date: Date; locked: boolean } | null>(null)

  function clearGuide() {
    guide.value = null
  }

  function moveGuide(e: PointerEvent, lane: string, time: Date, snapped: Date) {
    // An event shows its own hours, and a click there opens it.
    const overEvent = (e.target as HTMLElement).closest(
      '[data-slot="scheduler-event"]:not([data-background])'
    )
    if (!rules.isTimeOffered || e.pointerType === 'touch' || overEvent) {
      guide.value = null
      return
    }
    const locked = !!rules.isTimeDisabled?.(time) || !rules.isTimeOffered(snapped)
    guide.value = { lane, date: snapped, locked }
  }

  return { guide, moveGuide, clearGuide }
}

import { ref, toValue, type MaybeRefOrGetter } from 'vue'
import { useEventListener } from '@vueuse/core'
import { addDays, snapMinutes, startOfDay, toDate } from './helpers'
import type {
  SchedulerChangeKind,
  SchedulerEvent,
  SchedulerEventChange,
  SchedulerPreview,
  SchedulerView
} from './types'

/** Pixels the pointer moves before a press counts as a drag. */
export const DRAG_THRESHOLD = 4
const MINUTE = 60_000
const LANE = '[data-slot="scheduler-week-lane"], [data-slot="scheduler-day-column"]'
const WEEK_DAY = '[data-slot="scheduler-week-day"]'

/** A day column of the week view: where it starts, how wide a day is and its place in the week. */
export interface DayColumn {
  left: number
  width: number
  index: number
  count: number
}

interface DragState {
  event: SchedulerEvent
  kind: SchedulerChangeKind
  pointerId: number
  originX: number
  originY: number
  minutesPerPixel: number
  /** The day column pressed; absent where a drag cannot change the day. */
  day: DayColumn | null
  start: Date
  end: Date
  moved: boolean
}

interface Options {
  view: MaybeRefOrGetter<SchedulerView>
  hourRange: MaybeRefOrGetter<[number, number]>
  snapToMinutes: MaybeRefOrGetter<number>
  readonly: MaybeRefOrGetter<boolean>
  onChange: (change: SchedulerEventChange) => void
}

const shift = (date: Date, days: number, minutes: number) =>
  new Date(addDays(date, days).getTime() + minutes * MINUTE)

function snapToGrid(date: Date, snap: number): Date {
  const day = startOfDay(date)
  const minutes = (date.getTime() - day.getTime()) / MINUTE
  day.setMinutes(snapMinutes(minutes, snap))
  return day
}

/** The day column of the week view `target` is in, if any. */
export function measureDay(target: HTMLElement): DayColumn | null {
  const day = target.closest<HTMLElement>(WEEK_DAY)
  if (!day?.parentElement) return null
  const days = Array.from(day.parentElement.querySelectorAll<HTMLElement>(`:scope > ${WEEK_DAY}`))
  const { left, width } = day.getBoundingClientRect()
  return { left, width, index: days.indexOf(day), count: days.length }
}

/** Days from the column pressed to the one under the pointer, which stays inside the week. */
export function dayOffset(day: DayColumn | null, clientX: number): number {
  if (!day?.width) return 0
  const days = Math.floor((clientX - day.left) / day.width)
  return Math.min(Math.max(days, -day.index), day.count - 1 - day.index)
}

/**
 * Moves and stretches events. It lives in the scheduler root: a card dragged past midnight or to
 * another day is drawn in another column, which unmounts the card that started the drag.
 */
export function useEventDrag(options: Options) {
  const preview = ref<SchedulerPreview | null>(null)
  const interacting = ref(false)
  let state: DragState | null = null
  let suppressClick = false

  function stop() {
    state = null
    preview.value = null
    interacting.value = false
  }

  function start(event: SchedulerEvent, kind: SchedulerChangeKind | null, e: PointerEvent) {
    suppressClick = false
    if (!kind || toValue(options.readonly) || event.background || e.button !== 0) return
    const target = e.target as HTMLElement
    const lane = target.closest<HTMLElement>(LANE)
    const height = lane?.getBoundingClientRect().height ?? 0
    if (!height) return
    const [hourFrom, hourTo] = toValue(options.hourRange)
    state = {
      event,
      kind,
      pointerId: e.pointerId,
      originX: e.clientX,
      originY: e.clientY,
      minutesPerPixel: ((hourTo - hourFrom) * 60) / height,
      day: toValue(options.view) === 'week' ? measureDay(target) : null,
      start: toDate(event.start),
      end: toDate(event.end),
      moved: false
    }
    ;(e.currentTarget as HTMLElement | null)?.setPointerCapture?.(e.pointerId)
  }

  function onPointerMove(e: PointerEvent) {
    if (!state || e.pointerId !== state.pointerId) return
    const dx = e.clientX - state.originX
    const dy = e.clientY - state.originY
    if (!state.moved && Math.hypot(dx, dy) < DRAG_THRESHOLD) return
    state.moved = true
    interacting.value = true

    const snap = toValue(options.snapToMinutes)
    const minutes = dy * state.minutesPerPixel
    const shortest = Math.min(snap * MINUTE, state.end.getTime() - state.start.getTime())
    const days = dayOffset(state.day, e.clientX)
    let start = state.start
    let end = state.end
    if (state.kind === 'move') {
      const steps = Math.round(minutes / snap)
      start = shift(state.start, days, steps * snap)
      end = shift(state.end, days, steps * snap)
    } else if (state.kind === 'resize-start') {
      start = snapToGrid(shift(state.start, days, minutes), snap)
      if (end.getTime() - start.getTime() < shortest) start = new Date(end.getTime() - shortest)
    } else {
      end = snapToGrid(shift(state.end, days, minutes), snap)
      if (end.getTime() - start.getTime() < shortest) end = new Date(start.getTime() + shortest)
    }
    preview.value = { eventId: state.event.id, start, end }
  }

  function onPointerUp(e: PointerEvent) {
    if (!state || e.pointerId !== state.pointerId) return
    const { event, kind, moved, start, end } = state
    const landed = preview.value
    stop()
    if (!moved) return
    suppressClick = true
    if (!landed) return
    if (landed.start.getTime() === start.getTime() && landed.end.getTime() === end.getTime()) return
    options.onChange({ event, start: landed.start, end: landed.end, kind })
  }

  function onPointerCancel(e: PointerEvent) {
    if (state && e.pointerId === state.pointerId) stop()
  }

  function consumeClick(): boolean {
    const consumed = suppressClick
    suppressClick = false
    return consumed
  }

  useEventListener(window, 'pointermove', onPointerMove)
  useEventListener(window, 'pointerup', onPointerUp)
  useEventListener(window, 'pointercancel', onPointerCancel)
  useEventListener(window, 'keydown', (e: KeyboardEvent) => {
    if (e.key !== 'Escape' || !state) return
    e.preventDefault()
    suppressClick = state.moved
    stop()
  })

  return { preview, interacting, start, consumeClick }
}

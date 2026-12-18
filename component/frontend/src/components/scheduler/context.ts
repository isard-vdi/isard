import { createContext } from 'reka-ui'
import type { ComputedRef, Ref } from 'vue'
import type {
  SchedulerChangeKind,
  SchedulerCreatePayload,
  SchedulerDragRange,
  SchedulerEvent,
  SchedulerPreview,
  SchedulerRange,
  SchedulerSplit,
  SchedulerView
} from './types'

export interface SchedulerContext {
  // Reactive state
  view: Ref<SchedulerView>
  anchor: Ref<Date>
  range: ComputedRef<SchedulerRange>
  events: ComputedRef<SchedulerEvent[]>
  splits: ComputedRef<SchedulerSplit[]>
  hourRange: ComputedRef<[number, number]>
  snapToMinutes: ComputedRef<number>
  allowedViews: ComputedRef<SchedulerView[]>
  disabledSplitIds: ComputedRef<Set<string>>
  readonly: ComputedRef<boolean>
  locale: ComputedRef<string>
  scrollToHour: ComputedRef<number>

  // Format helpers (driven by useDateFormatter)
  headingValue: ComputedRef<string>
  formatHour: (h: number) => string
  formatDayLabel: (d: Date) => string
  formatFullDay: (d: Date) => string
  formatTime: (d: Date) => string
  formatEventRange: (start: Date, end: Date) => string
  weekdays: ComputedRef<string[]>

  // Navigation
  goPrev: () => void
  goNext: () => void
  goToday: () => void
  setView: (view: SchedulerView) => void
  setAnchor: (date: Date) => void

  // Drag-create
  dragRange: Ref<SchedulerDragRange | null>

  // Moving and stretching events
  /** Where an event being dragged would land. */
  preview: Ref<SchedulerPreview | null>
  /** An event is being dragged. */
  interacting: Ref<boolean>
  startEventDrag: (event: SchedulerEvent, kind: SchedulerChangeKind | null, e: PointerEvent) => void
  /** Whether a click is the end of a drag, and must not open the event. */
  consumeEventClick: () => boolean
  /** An event's context menu is open: no card takes the pointer, so a click only closes it. */
  menuOpen: Ref<boolean>

  now: Ref<Date>

  // Emit triggers
  emitEventClick: (event: SchedulerEvent, e: MouseEvent) => void
  emitCellClick: (date: Date, splitId?: string) => void
  emitLockedClick: (date: Date) => void
  emitDragCreate: (payload: SchedulerCreatePayload) => void

  // A11y
  cellId: (date: Date, splitId?: string) => string
  ariaLabel: ComputedRef<string>
}

export const [injectSchedulerContext, provideSchedulerContext] =
  createContext<SchedulerContext>('Scheduler')

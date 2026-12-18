import type { HTMLAttributes } from 'vue'

export type SchedulerView = 'day' | 'week' | 'month'

export type SchedulerEventVariant = 'default' | 'success' | 'warning' | 'destructive' | 'muted'

export type SchedulerEdge = 'start' | 'end'

/** Look of an event's part before a time, such as the one that can no longer be used. */
export interface SchedulerFade {
  until: Date
  /** Classes of that part, drawn under the text. */
  class: string
  /** Classes behind the title and the hours, to keep them readable. */
  textClass?: string
  /** Classes of a card that falls before the time from end to end. */
  wholeClass?: string
}

/** An entry of the menu a right click on an event opens. */
export interface SchedulerEventMenuItem {
  label: string
  onSelect: () => void
}

export interface SchedulerEvent {
  id: string
  start: Date | string
  end: Date | string
  title: string
  description?: string
  splitId?: string
  variant?: SchedulerEventVariant
  /** Drawn behind the other events of its slot; clicks and drags go through to the slot. */
  background?: boolean
  /** Can be dragged to another time, or another day in the week view. */
  movable?: boolean
  /** The edges that can be dragged to change its start or end. */
  resizable?: SchedulerEdge[]
  /** Icon shown on hover and keyboard focus, to hint at what a click does. */
  hoverIcon?: string
  /** Opened by a right click, or a long press on touch; none leaves the browser's own menu. */
  menu?: SchedulerEventMenuItem[]
  /** Only in the views with a time axis. */
  fade?: SchedulerFade
  class?: HTMLAttributes['class']
}

export type SchedulerChangeKind = 'move' | 'resize-start' | 'resize-end'

export interface SchedulerEventChange {
  event: SchedulerEvent
  start: Date
  end: Date
  kind: SchedulerChangeKind
}

export interface SchedulerPreview {
  eventId: string
  start: Date
  end: Date
}

export interface SchedulerSplit {
  id: string
  label: string
  variant?: 'default' | 'accent' | 'muted'
  hidden?: boolean
}

export interface SchedulerCreatePayload {
  start: Date
  end: Date
  splitId?: string
}

export interface SchedulerRange {
  start: Date
  end: Date
}

export interface SchedulerDragRange {
  start: Date
  end: Date
  splitId?: string
}

/** Look of a day's cell in the month view; only screen readers get the label. */
export interface SchedulerDayMark {
  class: string
  label?: string
  /** Icon of what a click does, shown in a circle when hovering the day. */
  icon?: string
  /** Classes of that circle, such as its background. */
  iconClass?: string
}

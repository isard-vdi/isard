import type { HTMLAttributes } from 'vue'

export type SchedulerView = 'day' | 'week' | 'month'

export type SchedulerEventVariant = 'default' | 'success' | 'warning' | 'destructive' | 'muted'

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
  class?: HTMLAttributes['class']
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

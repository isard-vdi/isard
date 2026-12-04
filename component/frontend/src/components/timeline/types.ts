import type { HTMLAttributes } from 'vue'

/** How much time one column holds. */
export type TimelineZoom = 'hour' | 'day' | 'week' | 'month'

export type TimelineItemVariant = 'default' | 'success' | 'warning' | 'destructive' | 'muted'

export type TimelineEdge = 'start' | 'end'

export interface TimelineRow {
  id: string
  label: string
  description?: string
}

export interface TimelineItem {
  id: string
  rowId: string
  start: Date | string
  end: Date | string
  title: string
  description?: string
  variant?: TimelineItemVariant
  movable?: boolean
  resizable?: TimelineEdge[]
  class?: HTMLAttributes['class']
}

export type TimelineChangeKind = 'move' | 'resize-start' | 'resize-end'

export interface TimelineItemChange {
  item: TimelineItem
  start: Date
  end: Date
  kind: TimelineChangeKind
}

export interface TimelineCreatePayload {
  rowId: string
  start: Date
  end: Date
}

export interface TimelineRange {
  start: Date
  end: Date
}

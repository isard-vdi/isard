import { createContext } from 'reka-ui'
import type { ComputedRef, Ref } from 'vue'
import type { ZoomConfig } from './helpers'
import type {
  TimelineCreatePayload,
  TimelineItem,
  TimelineItemChange,
  TimelineRow,
  TimelineZoom
} from './types'

export interface TimelineViewport {
  /** Horizontal position, in the track, of the middle of what is on screen. */
  centerX: () => number
  scrollToDate: (date: Date, align?: number) => Promise<void>
  goToday: () => Promise<void>
}

export interface TimelinePreview {
  itemId: string
  start: Date
  end: Date
}

export interface TimelineContext {
  zoom: Ref<TimelineZoom>
  allowedZooms: ComputedRef<TimelineZoom[]>
  config: ComputedRef<ZoomConfig>
  columns: Ref<number[]>
  trackWidth: ComputedRef<number>
  rows: ComputedRef<TimelineRow[]>
  items: ComputedRef<TimelineItem[]>
  readonly: ComputedRef<boolean>
  locale: ComputedRef<string>
  rowHeaderLabel: ComputedRef<string>
  now: Ref<Date>
  /** The date of the first column on screen, which the date dropdowns show. */
  focusDate: Ref<Date>
  /** Where an item being dragged would land. */
  preview: Ref<TimelinePreview | null>
  /** The range being drawn on an empty part of a row. */
  createRange: Ref<TimelineCreatePayload | null>
  /** A drag is in progress, so the columns must not be rebuilt. */
  interacting: Ref<boolean>

  x: (date: Date | string) => number
  dateAt: (x: number) => Date

  formatGroup: (date: Date) => string
  formatTick: (date: Date) => { small: string; main: string }
  formatRange: (start: Date, end: Date) => string

  setZoom: (zoom: TimelineZoom) => void
  recenter: (center: Date) => void
  registerViewport: (viewport: TimelineViewport | null) => void
  scrollToDate: (date: Date) => void
  goToday: () => void

  emitItemClick: (item: TimelineItem, e: MouseEvent | KeyboardEvent) => void
  emitItemChange: (change: TimelineItemChange) => void
  emitCellClick: (rowId: string, date: Date) => void
  emitDragCreate: (payload: TimelineCreatePayload) => void
}

export const [injectTimelineContext, provideTimelineContext] =
  createContext<TimelineContext>('Timeline')

import { ref } from 'vue'
import { useEventListener } from '@vueuse/core'
import { toDate } from '@/components/scheduler/helpers'
import { injectTimelineContext } from './context'
import { shiftSnap, snapDate } from './helpers'
import type { TimelineChangeKind, TimelineItem } from './types'

const DRAG_THRESHOLD = 4

interface DragState {
  kind: TimelineChangeKind
  pointerId: number
  originX: number
  startX: number
  endX: number
  start: Date
  end: Date
  moved: boolean
}

export function useItemDrag(item: () => TimelineItem) {
  const ctx = injectTimelineContext()
  const dragging = ref(false)
  let state: DragState | null = null
  let suppressClick = false

  function kindFor(target: HTMLElement): TimelineChangeKind | null {
    const edge = target.closest<HTMLElement>('[data-edge]')?.dataset.edge
    if (edge === 'start') return 'resize-start'
    if (edge === 'end') return 'resize-end'
    return item().movable ? 'move' : null
  }

  function stop() {
    state = null
    dragging.value = false
    ctx.preview.value = null
    ctx.interacting.value = false
  }

  function onPointerDown(e: PointerEvent) {
    e.stopPropagation()
    suppressClick = false
    if (ctx.readonly.value || e.button !== 0) return
    const kind = kindFor(e.target as HTMLElement)
    if (!kind) return
    const current = item()
    state = {
      kind,
      pointerId: e.pointerId,
      originX: e.clientX,
      startX: ctx.x(current.start),
      endX: ctx.x(current.end),
      start: toDate(current.start),
      end: toDate(current.end),
      moved: false
    }
    ;(e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId)
  }

  function onPointerMove(e: PointerEvent) {
    if (!state || e.pointerId !== state.pointerId) return
    const dx = e.clientX - state.originX
    if (!state.moved && Math.abs(dx) < DRAG_THRESHOLD) return
    state.moved = true
    dragging.value = true
    ctx.interacting.value = true

    const zoom = ctx.zoom.value
    const { columnWidth, msPerColumn, snapMs } = ctx.config.value
    const shortest = Math.min(snapMs, state.end.getTime() - state.start.getTime())
    let start = state.start
    let end = state.end
    if (state.kind === 'move') {
      const steps = Math.round((dx * msPerColumn) / columnWidth / snapMs)
      start = shiftSnap(zoom, state.start, steps)
      end = shiftSnap(zoom, state.end, steps)
    } else if (state.kind === 'resize-start') {
      start = snapDate(zoom, ctx.dateAt(state.startX + dx))
      if (end.getTime() - start.getTime() < shortest) start = new Date(end.getTime() - shortest)
    } else {
      end = snapDate(zoom, ctx.dateAt(state.endX + dx))
      if (end.getTime() - start.getTime() < shortest) end = new Date(start.getTime() + shortest)
    }
    ctx.preview.value = { itemId: item().id, start, end }
  }

  function onPointerUp(e: PointerEvent) {
    if (!state || e.pointerId !== state.pointerId) return
    const { kind, moved, start, end } = state
    const preview = ctx.preview.value
    ;(e.currentTarget as HTMLElement).releasePointerCapture?.(e.pointerId)
    stop()
    if (!moved) return
    suppressClick = true
    if (!preview) return
    if (preview.start.getTime() === start.getTime() && preview.end.getTime() === end.getTime()) {
      return
    }
    ctx.emitItemChange({ item: item(), start: preview.start, end: preview.end, kind })
  }

  function onPointerCancel() {
    if (state) stop()
  }

  /** Whether a click is the end of a drag, and must not open the item. */
  function consumeClick(): boolean {
    const consumed = suppressClick
    suppressClick = false
    return consumed
  }

  useEventListener(window, 'keydown', (e: KeyboardEvent) => {
    if (e.key !== 'Escape' || !state) return
    e.preventDefault()
    suppressClick = state.moved
    stop()
  })

  return { dragging, onPointerDown, onPointerMove, onPointerUp, onPointerCancel, consumeClick }
}

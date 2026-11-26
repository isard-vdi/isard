export { default as ViewerProgressFill } from './ViewerProgressFill.vue'
export { default as ViewerSelect } from './ViewerSelect.vue'
export { default as ViewerSelectDropdownItem } from './ViewerSelectDropdownItem.vue'
export { default as ViewerStatusFlag } from './ViewerStatusFlag.vue'

export interface Viewer {
  id: string
  loading: boolean
  // Why the viewer is not usable yet, or a caveat when it is (e.g. the RDP
  // step the desktop is in). Shown as the button tooltip and, on touch, as a
  // toast when the button is tapped, so the card never grows to show it.
  status?: string
  // 'warn' may be opened with a caveat (RDP unverifiable), 'error' the guest refused,
  // 'info' a plain fact with nothing to wait for (the desktop is shutting down).
  tone?: 'wait' | 'warn' | 'error' | 'info'
  // 0-100 while a check is running, so the button fills left to right. Absent
  // once the check has ended, whatever the result: a fill never stops halfway.
  progress?: number
  // TODO: should you pass loading for each viewer, or should the component manage it based on a global loading prop?
}

// Not pressable and not in error (still being checked, or the desktop is shutting
// down): drawn with the inactive button colours.
export const viewerIsLocked = (viewer: Viewer) => viewer.loading && viewer.tone !== 'error'

// Waiting for something that will happen on its own: the viewer shows a spinner.
export const viewerIsWaiting = (viewer: Viewer) =>
  viewer.loading && (viewer.tone === undefined || viewer.tone === 'wait')

// A caveat or an error: the button and the menu item open with a coloured flag.
export const viewerIsFlagged = (viewer: Viewer) => viewer.tone === 'warn' || viewer.tone === 'error'

// One background layer, with the flag's colour under its own corners: with the
// body colour below, an edge of it would show around the flag.
export const viewerFlagBackground = (viewer: Viewer, surface: 'button' | 'menu') => [
  'bg-transparent bg-[linear-gradient(90deg,var(--flag)_16px,var(--body)_16px)] hover:bg-transparent',
  viewer.tone === 'error' ? '[--flag:var(--error-600)]' : '[--flag:var(--warning-600)]',
  viewer.loading
    ? '[--body:var(--gray-warm-100)]'
    : surface === 'button'
      ? '[--body:var(--brand-700)] hover:[--body:var(--brand-800)]'
      : '[--body:transparent]'
]

// An error that cannot be opened: drawn inactive too, so grey always means "cannot be pressed".
export const viewerIsErrorLocked = (viewer: Viewer) => viewer.loading && viewer.tone === 'error'

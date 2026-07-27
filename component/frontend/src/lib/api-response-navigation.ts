interface RouteTarget {
  name: string
  params?: Record<string, string>
}

export interface ApiResponseNavigationDeps {
  logout: () => void
  navigate: (to: RouteTarget) => void
  replace: (to: RouteTarget) => void
}

export function handleApiResponseNavigation(
  status: number,
  method: string,
  meta: Record<string, unknown> | undefined,
  deps: ApiResponseNavigationDeps
): void {
  if (meta?.skipErrorNavigation) {
    return
  }
  if (status === 401) {
    deps.logout()
  }
  if ([403, 500].includes(status)) {
    // A failed read means the page itself cannot load, so going back to it
    // would only fail again: the error page takes its place in the history.
    const go = method === 'GET' ? deps.replace : deps.navigate
    go({ name: 'error', params: { code: String(status) } })
  } else if (status === 503) {
    deps.navigate({ name: 'maintenance' })
  }
}

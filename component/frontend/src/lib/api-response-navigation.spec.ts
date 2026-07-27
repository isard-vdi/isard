import { describe, it, expect, vi } from 'vitest'
import { handleApiResponseNavigation } from './api-response-navigation'

const deps = () => ({ logout: vi.fn(), navigate: vi.fn(), replace: vi.fn() })

describe('handleApiResponseNavigation', () => {
  it('sends the user to the error page on a server error', () => {
    const d = deps()

    handleApiResponseNavigation(500, 'POST', undefined, d)

    expect(d.navigate).toHaveBeenCalledWith({ name: 'error', params: { code: '500' } })
  })

  it('replaces the page that failed to load instead of stacking the error page on it', () => {
    const d = deps()

    handleApiResponseNavigation(500, 'GET', undefined, d)

    expect(d.replace).toHaveBeenCalledWith({ name: 'error', params: { code: '500' } })
    expect(d.navigate).not.toHaveBeenCalled()
  })

  it('sends the user to the maintenance page on 503', () => {
    const d = deps()

    handleApiResponseNavigation(503, 'POST', undefined, d)

    expect(d.navigate).toHaveBeenCalledWith({ name: 'maintenance' })
  })

  it('logs the user out on 401', () => {
    const d = deps()

    handleApiResponseNavigation(401, 'POST', undefined, d)

    expect(d.logout).toHaveBeenCalled()
  })

  it('leaves a best-effort call where it is', () => {
    const d = deps()

    handleApiResponseNavigation(500, 'POST', { skipErrorNavigation: true }, d)

    expect(d.navigate).not.toHaveBeenCalled()
    expect(d.replace).not.toHaveBeenCalled()
    expect(d.logout).not.toHaveBeenCalled()
  })

  it('does nothing on a successful response', () => {
    const d = deps()

    handleApiResponseNavigation(200, 'POST', undefined, d)

    expect(d.navigate).not.toHaveBeenCalled()
    expect(d.logout).not.toHaveBeenCalled()
  })
})

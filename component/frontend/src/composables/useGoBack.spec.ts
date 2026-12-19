import { beforeEach, describe, expect, it, vi } from 'vitest'

const router = vi.hoisted(() => ({
  options: { history: { state: {} as { back?: string | null } } },
  resolve: (path: string) => ({ name: path.split('/')[1] }),
  back: vi.fn(),
  push: vi.fn()
}))
vi.mock('vue-router', () => ({ useRouter: () => router }))

import { useGoBack } from './useGoBack'

describe('useGoBack', () => {
  beforeEach(() => {
    router.back.mockClear()
    router.push.mockClear()
  })

  it('moves back in the history to an expected page', () => {
    router.options.history.state = { back: '/deployments/d1' }
    useGoBack(['deployments'], () => ({ name: 'desktops' }))()
    expect(router.back).toHaveBeenCalledOnce()
    expect(router.push).not.toHaveBeenCalled()
  })

  it.each([
    ['there is no previous page', null],
    ['the previous page is another one', '/login']
  ])('opens the fallback when %s', (_, back) => {
    router.options.history.state = { back }
    useGoBack(['deployments'], () => ({ name: 'desktops' }))()
    expect(router.back).not.toHaveBeenCalled()
    expect(router.push).toHaveBeenCalledWith({ name: 'desktops' })
  })
})

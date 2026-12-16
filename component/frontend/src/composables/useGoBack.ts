import { useRouter, type RouteLocationRaw } from 'vue-router'

/**
 * Goes back to the previous page when it is one of `origins`, by route name, or else opens
 * `fallback`: there may be no previous page, or one that makes no sense to return to. It moves in
 * the history rather than opening the page again, so that two pages never send to each other.
 */
export function useGoBack(origins: string[], fallback: () => RouteLocationRaw) {
  const router = useRouter()

  return () => {
    const { back } = router.options.history.state
    const name = typeof back === 'string' ? router.resolve(back).name : undefined
    if (typeof name === 'string' && origins.includes(name)) router.back()
    else void router.push(fallback())
  }
}

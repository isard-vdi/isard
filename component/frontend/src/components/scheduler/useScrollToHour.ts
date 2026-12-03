import { watch, type Ref } from 'vue'
import { injectSchedulerContext } from './context'

export function useScrollToHour(root: Readonly<Ref<HTMLElement | null>>) {
  const ctx = injectSchedulerContext()
  watch(
    [root, () => ctx.view.value],
    ([el]) => {
      const hour = ctx.scrollToHour.value
      if (!el) return
      const cells = el.querySelectorAll<HTMLElement>('[data-slot="scheduler-time-axis-cell"]')
      const first = cells[0]
      const target = cells[hour - ctx.hourRange.value[0]]
      if (!first || !target) return
      el.scrollTop = target.getBoundingClientRect().top - first.getBoundingClientRect().top
    },
    { flush: 'post' }
  )
}

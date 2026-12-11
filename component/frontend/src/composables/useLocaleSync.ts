import { computed, watch } from 'vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'

import {
  apiV4LoginConfigOptions,
  getUserDetailsOptions,
  setUserLanguageMutation
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'
import { browserLocale, localeFromLang, setLocale } from '@/lib/i18n'
import { decideLocaleSync, forcedLocale } from '@/lib/locale-preference'

export function useLocaleSync() {
  const queryClient = useQueryClient()

  const userDetails = useQuery({ ...getUserDetailsOptions(), refetchOnMount: 'always' })
  const loginConfig = useQuery({
    ...apiV4LoginConfigOptions(),
    retry: false,
    refetchOnMount: 'always'
  })
  const { mutate: saveLanguage } = useMutation(setUserLanguageMutation())

  const ready = computed(
    () =>
      userDetails.isSuccess.value &&
      userDetails.isFetchedAfterMount.value &&
      loginConfig.isFetchedAfterMount.value
  )

  let done = false
  watch(
    ready,
    (isReady) => {
      if (!isReady || done) return
      done = true

      const decision = decideLocaleSync({
        savedLang: userDetails.data.value?.lang,
        forced: forcedLocale(loginConfig.data.value),
        browser: localeFromLang(localStorage.language) ?? browserLocale()
      })

      setLocale(decision.apply)
      localStorage.language = decision.apply

      if (decision.save) {
        saveLanguage(
          { body: { lang: decision.save } },
          {
            onSuccess: () =>
              queryClient.invalidateQueries({ queryKey: getUserDetailsOptions().queryKey })
          }
        )
      }
    },
    { immediate: true }
  )
}

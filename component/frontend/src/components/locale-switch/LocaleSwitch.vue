<script setup lang="ts">
import { defineModel, onMounted, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useMutation } from '@tanstack/vue-query'
import { toast } from '@/components/ui/toast'
import {
  Select,
  SelectTrigger,
  SelectValue,
  SelectContent,
  SelectGroup,
  SelectItem
} from '@/components/ui/select'
import { setUserLanguageMutation } from '@/gen/oas/apiv4/@tanstack/vue-query.gen'
import { Locale, i18n, langFromLocale, setLocale } from '@/lib/i18n'

const props = withDefaults(defineProps<{ save?: boolean }>(), { save: false })

const { t } = useI18n()
const { mutate: saveLanguage } = useMutation(setUserLanguageMutation())

let previousLocale = i18n.global.locale.value as Locale
let applying: Promise<void> = Promise.resolve()

const locale = defineModel<Locale>({
  default: i18n.global.locale.value as Locale,
  set(newLocale) {
    if (newLocale !== i18n.global.locale.value) {
      previousLocale = i18n.global.locale.value as Locale
      applying = setLocale(newLocale)
      localStorage.language = newLocale
    }

    return newLocale
  }
})

// Ensure the sync between the switch and the locale
onMounted(() => {
  locale.value = i18n.global.locale.value as Locale
})

const onPick = (newLocale: unknown) => {
  if (!props.save) return
  const revertTo = previousLocale
  saveLanguage(
    { body: { lang: langFromLocale(newLocale as Locale) } },
    {
      onError: async () => {
        await applying.catch(() => undefined)
        await setLocale(revertTo)
        localStorage.language = revertTo
        toast.error(t('components.locale-switch.save-error'))
      }
    }
  )
}

watch(i18n.global.locale, (newI18n) => {
  if (locale.value !== newI18n) {
    locale.value = newI18n as Locale
  }
})
</script>

<template>
  <Select v-model="locale" @update:model-value="onPick">
    <SelectTrigger>
      <SelectValue placeholder="Select language" />
    </SelectTrigger>
    <SelectContent>
      <SelectGroup>
        <SelectItem v-for="(id, name) in Locale" :key="id" :value="id">{{ name }}</SelectItem>
      </SelectGroup>
    </SelectContent>
  </Select>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import { useQuery, useMutation } from '@tanstack/vue-query'

import { describeApiError } from '@/lib/api-errors'

import {
  getTemplateTreeOptions,
  convertTemplateToDesktopMutation
} from '@/gen/oas/apiv4/@tanstack/vue-query.gen'

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { FeaturedIconOutline } from '@/components/icon/featured-outline'
import { Icon } from '@/components/icon'
import { Modal } from '@/components/modal'
import { Skeleton } from '@/components/ui/skeleton'
import { Spinner } from '@/components/ui/spinner'
import { InputField } from '@/components/input-field'
import TemplateDependenciesTable from '../TemplateDependenciesTable.vue'
import { Field, FieldDescription, FieldError, FieldLabel } from '@/components/ui/field'
import { useForm } from '@tanstack/vue-form'
import { provideFormSchema } from '@/composables/useFormSchema'
import * as z from 'zod'

const { t, te } = useI18n()

interface Props {
  open?: boolean
  templateId: string
  templateName: string
}

const props = withDefaults(defineProps<Props>(), {
  open: false
})

const emit = defineEmits<{
  close: []
}>()

const {
  data: templateTree,
  isPending: templateTreeIsPending,
  isError: templateTreeIsError
} = useQuery(
  getTemplateTreeOptions({
    path: { template_id: props.templateId }
  })
)

const filteredDomains = computed(() => {
  if (!templateTree.value) return []

  const dependencies = [
    ...(templateTree.value.domains ?? []),
    ...(templateTree.value.deployments ?? [])
  ]

  // remove the current template from the dependencies
  return dependencies.filter((domain) => {
    return domain.id !== props.templateId
  })
})

const hasOwnedDerivatives = computed(() => filteredDomains.value.some((domain) => !!domain.id))

const {
  mutateAsync: convertTemplateAsync,
  isPending: convertTemplateIsPending,
  isError: convertTemplateIsError,
  error: convertTemplateError
} = useMutation({
  ...convertTemplateToDesktopMutation(),
  onSuccess: () => {
    emit('close')
  }
})

const convertErrorMessage = computed(() =>
  convertTemplateIsError.value
    ? describeApiError(convertTemplateError.value, { t, te }, 'convert-template')
    : null
)

const convertBlocked = computed(() => {
  return (
    convertTemplateIsPending.value ||
    (templateTree.value && (templateTree.value.pending || templateTree.value.is_duplicated)) ||
    filteredDomains.value.length > 0 ||
    templateTreeIsError.value
  )
})

const convertBlockedReason = computed(() => {
  if (templateTree.value && templateTree.value.is_duplicated) {
    return 'duplicated'
  }
  if (templateTree.value && templateTree.value.pending) {
    return 'pending'
  }
  if (filteredDomains.value.length > 0) {
    return 'dependencies'
  }
  if (templateTreeIsError.value) {
    return 'error'
  }
  return null
})

const nameLabel = t('components.templates.convert-to-desktop-modal.form.name.label')

// Same bounds as the API's TemplateToDesktopRequest.name.
const formSchema = z.object({
  name: z
    .string()
    .trim()
    .min(1, t('components.form.validation.required', { field: nameLabel }))
    .pipe(
      z
        .string()
        .min(4, t('components.form.validation.min-length', { field: nameLabel, min: 4 }))
        .max(50, t('components.form.validation.max-length', { field: nameLabel, max: 50 }))
    )
})

provideFormSchema(formSchema)
const form = useForm({
  defaultValues: {
    name: props.templateName
  },
  validators: {
    onChange: formSchema,
    onSubmit: formSchema
  },
  onSubmit: async ({ value }) => {
    const parsed = formSchema.safeParse(value)
    if (!parsed.success) return
    await convertTemplateAsync({
      path: { template_id: props.templateId },
      body: {
        name: parsed.data.name
      }
    })
  }
})

const formValues = form.useStore((state) => state.values)
const nameIsValid = computed(() => formSchema.safeParse(formValues.value).success)

function submit() {
  if (convertBlocked.value || !nameIsValid.value) return
  form.handleSubmit()
}

function isInvalid(field) {
  return field.state.meta.isTouched && !field.state.meta.isValid
}
</script>

<template>
  <Modal
    :open="props.open"
    level="danger"
    :size="hasOwnedDerivatives ? '5xl' : 'lg'"
    :title="t('components.templates.convert-to-desktop-modal.title', { name: props.templateName })"
    @close="emit('close')"
  >
    <div>
      <div v-if="convertErrorMessage" class="my-4 w-full flex justify-center">
        <Alert variant="destructive" class="max-w-256 w-full">
          <FeaturedIconOutline kind="outline" color="error" />
          <AlertDescription>{{ convertErrorMessage }}</AlertDescription>
        </Alert>
      </div>

      <div
        v-if="templateTreeIsPending"
        class="w-full h-64 flex flex-col items-center justify-center"
      >
        <Spinner />
      </div>

      <template v-else-if="convertBlocked">
        <div v-if="convertBlocked && convertBlockedReason" class="my-6 w-full flex justify-center">
          <Alert variant="destructive" class="max-w-256 w-full">
            <FeaturedIconOutline kind="outline" color="error" />

            <AlertTitle class="font-bold text-gray-warm-700 mb-2">{{
              t('components.templates.convert-to-desktop-modal.alert.title')
            }}</AlertTitle>
            <AlertDescription>{{
              t(
                `components.templates.convert-to-desktop-modal.alert.description.${convertBlockedReason}`
              )
            }}</AlertDescription>
          </Alert>
        </div>
        <TemplateDependenciesTable v-if="filteredDomains.length > 0" :items="filteredDomains" />
      </template>

      <div v-else class="w-full flex flex-col items-center justify-center">
        <form class="flex flex-col gap-5 max-w-256 w-full" @submit.prevent="submit">
          <form.Field v-slot="{ field }" name="name">
            <Field :data-invalid="isInvalid(field)">
              <FieldLabel :for="field.name">{{
                t('components.templates.convert-to-desktop-modal.form.name.label')
              }}</FieldLabel>
              <InputField
                :id="field.name"
                :name="field.name"
                :model-value="field.state.value"
                :aria-invalid="isInvalid(field)"
                :destructive="isInvalid(field)"
                autocomplete="off"
                type="text"
                @blur="field.handleBlur"
                @input="field.handleChange($event.target.value)"
              />
              <FieldDescription>{{
                t('components.templates.convert-to-desktop-modal.form.name.description')
              }}</FieldDescription>
              <FieldError v-if="isInvalid(field)" :errors="field.state.meta.errors" />
            </Field>
          </form.Field>
        </form>
      </div>
    </div>
    <template #footer>
      <Button hierarchy="link-gray" @click="emit('close')">{{
        t('components.templates.convert-to-desktop-modal.cancel')
      }}</Button>

      <Button
        v-if="!templateTreeIsPending"
        type="submit"
        hierarchy="primary"
        :disabled="convertBlocked || !nameIsValid"
        @click="submit"
      >
        <Icon
          v-if="convertTemplateIsPending"
          class="motion-safe:animate-[spin_2s_linear_infinite]"
          name="loading-02"
          stroke-color="currentColor"
        />
        {{ t('components.templates.convert-to-desktop-modal.confirm') }}
      </Button>
      <Skeleton v-else class="h-full w-32" />
    </template>
  </Modal>
</template>

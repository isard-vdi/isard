<script setup lang="ts">
import { computed, nextTick, useId, useTemplateRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useForm } from '@tanstack/vue-form'
import { CircleAlert, TriangleAlert } from 'lucide-vue-next'

import { Modal } from '@/components/modal'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Field, FieldError, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { InputGroup } from '@/components/ui/input-group'
import { provideFormSchema } from '@/composables/useFormSchema'
import { bookingEventSchema, toLocalDate, type BookingEventDraft } from '@/lib/booking/schema'

interface Props {
  open: boolean
  draft: BookingEventDraft
  mode?: 'create' | 'details'
  deletable?: boolean
  deleting?: boolean
  submitting?: boolean
  apiError?: string
  notice?: string
  overridableWindows?: { start: Date; end: Date }[]
}

const {
  open,
  draft,
  mode = 'create',
  deletable = true,
  deleting = false,
  submitting = false,
  apiError = '',
  notice = '',
  overridableWindows = []
} = defineProps<Props>()

const emit = defineEmits<{
  close: []
  submit: [draft: BookingEventDraft]
  delete: []
}>()

const { t } = useI18n()

type FieldName = keyof BookingEventDraft

const uid = useId()
const formId = `${uid}-form`
const apiErrorId = `${uid}-api-error`
const inputId = (name: FieldName) => `${uid}-${name}`
const errorId = (name: FieldName) => `${uid}-${name}-error`

provideFormSchema(bookingEventSchema)
const form = useForm({
  defaultValues: { ...draft },
  validators: { onChange: bookingEventSchema, onSubmit: bookingEventSchema },
  onSubmit: ({ value }) => emit('submit', { ...value })
})

watch(
  () => [open, draft] as const,
  ([isOpen]) => {
    if (isOpen) form.reset({ ...draft })
  },
  { immediate: true }
)

const values = form.useStore((state) => state.values)
const readonly = computed(() => mode === 'details')
const touchesOverridable = computed(() => {
  if (readonly.value || !overridableWindows.length) return false
  const start = toLocalDate(values.value.startDate, values.value.startTime)
  const end = toLocalDate(values.value.endDate, values.value.endTime)
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return false
  return overridableWindows.some((window) => window.start < end && window.end > start)
})

const formElement = useTemplateRef<HTMLFormElement>('formElement')

async function onSubmit() {
  if (readonly.value) return
  await form.handleSubmit()
  if (form.state.isValid) return
  await nextTick()
  formElement.value?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus()
}

interface FieldMeta {
  isTouched: boolean
  isValid: boolean
  errors: readonly unknown[]
}

const showsError = (meta: FieldMeta) =>
  !readonly.value && (meta.isTouched || form.state.submissionAttempts > 0) && !meta.isValid

const boxClass = (meta: FieldMeta) =>
  showsError(meta) ? 'border-error-600 focus-within:border-error-600' : 'border-gray-warm-500'

const BOOKING_ERROR_CODES = ['past-booking', 'end-before-start', 'minimum-time']

const fieldLabel = (name: FieldName) =>
  t(
    {
      title: 'components.bookings.item.modal.title',
      startDate: 'components.bookings.item.modal.start-date',
      startTime: 'components.bookings.item.modal.start-time',
      endDate: 'components.bookings.item.modal.end-date',
      endTime: 'components.bookings.item.modal.end-time'
    }[name]
  )

function errorText(name: FieldName, errors: readonly unknown[]): string {
  const first = errors[0] as { message?: string } | string | undefined
  const code = typeof first === 'string' ? first : first?.message
  if (!code) return ''
  if (BOOKING_ERROR_CODES.includes(code)) return t(`components.bookings.errors.${code}`)
  const field = fieldLabel(name)
  if (code === 'max-length') return t('components.form.validation.max-length', { field, max: 80 })
  if (code === 'required') return t('components.form.validation.required', { field })
  return t('components.form.validation.invalid-value', { field })
}

const describedBy = (name: FieldName, meta: FieldMeta) =>
  [showsError(meta) && errorId(name), apiError && apiErrorId].filter(Boolean).join(' ') || undefined

const fields: { name: FieldName; type: 'text' | 'date' | 'time'; required: boolean }[] = [
  { name: 'startDate', type: 'date', required: true },
  { name: 'startTime', type: 'time', required: true },
  { name: 'endDate', type: 'date', required: true },
  { name: 'endTime', type: 'time', required: true }
]
</script>

<template>
  <Modal
    :open="open"
    size="lg"
    :title="t(`components.bookings.item.modal.${readonly ? 'details' : 'create'}.modal-title`)"
    :description="
      t(`components.bookings.item.modal.${readonly ? 'details' : 'create'}.description`)
    "
    @close="emit('close')"
  >
    <slot name="details" />
    <form
      :id="formId"
      ref="formElement"
      data-slot="booking-event-form"
      class="grid grid-cols-1 gap-4 pt-2 pb-4 sm:grid-cols-2"
      novalidate
      @submit.prevent.stop="onSubmit"
    >
      <form.Field v-slot="{ field }" name="title">
        <Field class="sm:col-span-2" :data-invalid="showsError(field.state.meta)">
          <FieldLabel :for="inputId('title')" :required="false">
            {{ fieldLabel('title') }}
          </FieldLabel>
          <InputGroup
            :destructive="showsError(field.state.meta)"
            :class="boxClass(field.state.meta)"
          >
            <Input
              :id="inputId('title')"
              :name="field.name"
              :model-value="field.state.value"
              autocomplete="off"
              maxlength="80"
              :readonly="readonly"
              :placeholder="t('components.bookings.item.modal.title-placeholder')"
              :aria-invalid="showsError(field.state.meta)"
              :aria-describedby="describedBy('title', field.state.meta)"
              @blur="field.handleBlur"
              @update:model-value="(value) => field.handleChange(String(value ?? ''))"
            />
          </InputGroup>
          <FieldError
            v-if="showsError(field.state.meta)"
            :id="errorId('title')"
            :errors="[errorText('title', field.state.meta.errors)]"
          />
        </Field>
      </form.Field>
      <form.Field v-for="item in fields" :key="item.name" v-slot="{ field }" :name="item.name">
        <Field :data-invalid="showsError(field.state.meta)">
          <FieldLabel :for="inputId(item.name)" :required="item.required && !readonly">
            {{ fieldLabel(item.name) }}
          </FieldLabel>
          <InputGroup
            :destructive="showsError(field.state.meta)"
            :class="boxClass(field.state.meta)"
          >
            <Input
              :id="inputId(item.name)"
              :name="field.name"
              :type="item.type"
              :model-value="field.state.value"
              :readonly="readonly"
              :aria-required="item.required && !readonly"
              :aria-invalid="showsError(field.state.meta)"
              :aria-describedby="describedBy(item.name, field.state.meta)"
              @blur="field.handleBlur"
              @update:model-value="(value) => field.handleChange(String(value ?? ''))"
            />
          </InputGroup>
          <FieldError
            v-if="showsError(field.state.meta)"
            :id="errorId(item.name)"
            :errors="[errorText(item.name, field.state.meta.errors)]"
          />
        </Field>
      </form.Field>
      <Alert
        v-if="notice"
        variant="destructive"
        role="status"
        data-slot="booking-start-adjusted"
        class="sm:col-span-2"
      >
        <CircleAlert class="size-5 text-error-600" aria-hidden="true" />
        <AlertDescription class="text-error-700">{{ notice }}</AlertDescription>
      </Alert>
      <Alert
        v-if="touchesOverridable"
        variant="warning"
        role="status"
        data-slot="booking-overridable-warning"
        class="sm:col-span-2"
      >
        <TriangleAlert class="size-5 text-warning-600" aria-hidden="true" />
        <AlertDescription class="text-warning-900">
          {{ t('components.bookings.item.modal.create.overridable-warning') }}
        </AlertDescription>
      </Alert>
      <Alert
        v-if="apiError"
        :id="apiErrorId"
        variant="destructive"
        data-slot="booking-api-error"
        class="sm:col-span-2"
      >
        <CircleAlert class="size-5 text-error-600" aria-hidden="true" />
        <AlertDescription class="text-error-700">{{ apiError }}</AlertDescription>
      </Alert>
    </form>
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <Button hierarchy="secondary-gray" @click="emit('close')">
          {{ t('components.bookings.item.modal.cancel') }}
        </Button>
        <Button
          v-if="readonly && deletable"
          hierarchy="destructive"
          :disabled="deleting"
          :aria-busy="deleting"
          @click="emit('delete')"
        >
          {{ t('components.bookings.item.modal.delete.button') }}
        </Button>
        <Button
          v-else-if="!readonly"
          hierarchy="primary"
          type="submit"
          :form="formId"
          :disabled="submitting"
          :aria-busy="submitting"
        >
          {{ t('components.bookings.item.modal.create.button') }}
        </Button>
      </div>
    </template>
  </Modal>
</template>

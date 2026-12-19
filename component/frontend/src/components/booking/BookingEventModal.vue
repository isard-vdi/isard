<script setup lang="ts">
import { computed, nextTick, ref, useId, useTemplateRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useEventListener } from '@vueuse/core'
import { useForm } from '@tanstack/vue-form'
import { CircleAlert, TriangleAlert } from 'lucide-vue-next'

import { CopyIcon } from '@/components/icon'
import { Modal } from '@/components/modal'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Field, FieldError, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { InputGroup } from '@/components/ui/input-group'
import { provideFormSchema } from '@/composables/useFormSchema'
import {
  bookingEventSchema,
  toLocalDate,
  type BookingConfirmStep,
  type BookingEventDraft
} from '@/lib/booking/schema'

interface Props {
  open: boolean
  draft: BookingEventDraft
  /** The booking shown, whose id Ctrl+Alt+I reveals. None when creating. */
  bookingId?: string
  mode?: 'create' | 'edit' | 'details'
  /** The booking can no longer change, so the details say it can only be deleted. */
  locked?: boolean
  deletable?: boolean
  /** A confirmation shown in place of the form. */
  step?: BookingConfirmStep | null
  deleting?: boolean
  submitting?: boolean
  apiError?: string
  notice?: string
  overridableWindows?: { start: Date; end: Date }[]
}

const {
  open,
  draft,
  bookingId = '',
  mode = 'create',
  locked = false,
  deletable = true,
  step = null,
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
  back: []
  confirm: []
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

// Ctrl+Alt+I shows the booking's id, to debug, as in the other modals. Hidden again on closing.
const showId = ref(false)
useEventListener(window, 'keydown', (event: KeyboardEvent) => {
  if (!open || !bookingId) return
  if (event.ctrlKey && event.altKey && event.key.toLowerCase() === 'i') showId.value = !showId.value
})
watch(
  () => open,
  (isOpen) => {
    if (!isOpen) showId.value = false
  }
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

const titleKey = computed(
  () => `components.bookings.item.modal.${mode === 'create' ? 'create' : 'details'}.modal-title`
)
const stepRefused = computed(() => !!step && !!apiError)
const description = computed(() => {
  if (step) return step.description
  return mode === 'details' ? undefined : t(`components.bookings.item.modal.${mode}.description`)
})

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
    :title="step ? step.title : t(titleKey)"
    :description="description"
    @close="emit('close')"
  >
    <div
      v-if="showId && bookingId && !step"
      data-slot="booking-id"
      class="flex min-w-0 items-center gap-1.5 pb-2"
    >
      <span class="shrink-0 text-[10px] font-bold uppercase tracking-wide text-brand-700">
        {{ t('components.bookings.item.modal.id') }}
      </span>
      <div
        class="flex w-fit min-w-0 items-center gap-2.5 rounded-lg border border-gray-warm-200 bg-gray-warm-100 px-2 py-1 shadow-xs"
      >
        <span class="min-w-0 truncate text-sm">{{ bookingId }}</span>
        <CopyIcon :value="bookingId" size="md" stroke-color="gray-warm-600" />
      </div>
    </div>
    <slot name="details" />
    <form
      v-show="!step"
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
          <InputGroup :readonly="readonly" :destructive="showsError(field.state.meta)">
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
          <InputGroup :readonly="readonly" :destructive="showsError(field.state.meta)">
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
        v-if="locked"
        variant="warning"
        role="status"
        data-slot="booking-locked"
        class="sm:col-span-2"
      >
        <TriangleAlert class="size-5 text-warning-600" aria-hidden="true" />
        <AlertDescription class="text-warning-900">
          {{ t('components.bookings.item.modal.details.locked') }}
        </AlertDescription>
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
    </form>
    <Alert
      v-if="notice"
      variant="destructive"
      role="status"
      data-slot="booking-start-adjusted"
      class="mb-4"
    >
      <CircleAlert class="size-5 text-error-600" aria-hidden="true" />
      <AlertDescription class="text-error-700">{{ notice }}</AlertDescription>
    </Alert>
    <Alert
      v-if="step?.alert && !stepRefused"
      variant="warning"
      data-slot="booking-confirm-alert"
      class="my-4"
    >
      <TriangleAlert class="size-5 text-warning-600" aria-hidden="true" />
      <AlertDescription class="text-warning-900">{{ step.alert.text }}</AlertDescription>
    </Alert>
    <Alert
      v-if="apiError"
      :id="apiErrorId"
      variant="destructive"
      data-slot="booking-api-error"
      class="mb-4"
    >
      <CircleAlert class="size-5 text-error-600" aria-hidden="true" />
      <AlertDescription class="text-error-700">{{ apiError }}</AlertDescription>
    </Alert>
    <template #footer>
      <div v-if="step" class="flex w-full justify-end gap-2">
        <Button hierarchy="secondary-gray" :disabled="submitting" @click="emit('back')">
          {{ t('components.bookings.item.modal.back') }}
        </Button>
        <Button
          hierarchy="primary"
          :disabled="submitting || stepRefused"
          :aria-busy="submitting"
          @click="emit('confirm')"
        >
          {{ step.action }}
        </Button>
      </div>
      <div v-else-if="mode === 'edit'" class="flex w-full items-center justify-between gap-2">
        <Button
          v-if="deletable"
          hierarchy="destructive"
          :disabled="deleting"
          :aria-busy="deleting"
          @click="emit('delete')"
        >
          {{ t('components.bookings.item.modal.delete.button') }}
        </Button>
        <div class="ml-auto flex gap-2">
          <Button hierarchy="secondary-gray" @click="emit('close')">
            {{ t('components.bookings.item.modal.cancel') }}
          </Button>
          <Button
            hierarchy="primary"
            type="submit"
            :form="formId"
            :disabled="submitting"
            :aria-busy="submitting"
          >
            {{ t('components.bookings.item.modal.edit.button') }}
          </Button>
        </div>
      </div>
      <div v-else class="flex w-full justify-end gap-2">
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

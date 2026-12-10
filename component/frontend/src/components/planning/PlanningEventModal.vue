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
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue
} from '@/components/ui/select'
import { provideFormSchema } from '@/composables/useFormSchema'
import {
  planningEventSchema,
  type PlanningCardOption,
  type PlanningConfirmStep,
  type PlanningDraft,
  type PlanningModalMode
} from '@/lib/planning/schema'
import PlanningBookingsTable from './PlanningBookingsTable.vue'

interface Props {
  open: boolean
  mode: PlanningModalMode
  draft: PlanningDraft
  cards: PlanningCardOption[]
  /** The plan has started: only its end can change. */
  startLocked?: boolean
  /** The plan has finished: it can only be deleted. */
  readonly?: boolean
  /** The dates picked were in the past and the draft was moved to start now. */
  movedToNow?: boolean
  bookingsCount?: number | null
  /** A confirmation to show in place of the form. */
  step?: PlanningConfirmStep | null
  submitting?: boolean
  deleting?: boolean
  apiError?: string
}

const {
  open,
  mode,
  draft,
  cards,
  startLocked = false,
  readonly = false,
  movedToNow = false,
  bookingsCount = null,
  step = null,
  submitting = false,
  deleting = false,
  apiError = ''
} = defineProps<Props>()

const emit = defineEmits<{
  close: []
  submit: [draft: PlanningDraft]
  delete: []
  confirm: []
  back: []
}>()

const { t } = useI18n()

type FieldName = keyof PlanningDraft
type DateFieldName = Exclude<FieldName, 'cardId' | 'subitemId'>

const uid = useId()
const formId = `${uid}-form`
const apiErrorId = `${uid}-api-error`
const inputId = (name: FieldName) => `${uid}-${name}`
const errorId = (name: FieldName) => `${uid}-${name}-error`

provideFormSchema(planningEventSchema)
const form = useForm({
  defaultValues: { ...draft },
  validators: { onChange: planningEventSchema, onSubmit: planningEventSchema },
  onSubmit: ({ value }) => emit('submit', { ...value })
})

watch(
  () => [open, draft] as const,
  ([isOpen]) => {
    if (isOpen) form.reset({ ...draft })
  },
  { immediate: true }
)

const cardId = form.useStore((state) => state.values.cardId)
const profiles = computed(() => cards.find((card) => card.id === cardId.value)?.profiles ?? [])
const cardName = computed(() => cards.find((card) => card.id === draft.cardId)?.name ?? '')

function onCardChange(value: string) {
  const next = cards.find((card) => card.id === value)
  if (!next?.profiles.includes(form.getFieldValue('subitemId'))) {
    form.setFieldValue('subitemId', next?.profiles.length === 1 ? next.profiles[0] : '')
  }
}

const formElement = useTemplateRef<HTMLFormElement>('formElement')

async function onSubmit() {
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
  (meta.isTouched || form.state.submissionAttempts > 0) && !meta.isValid

const boxClass = (meta: FieldMeta) =>
  showsError(meta) ? 'border-error-600 focus-within:border-error-600' : 'border-gray-warm-500'

const fieldLabel = (name: FieldName) =>
  t(
    {
      cardId: 'components.planning.modal.card',
      subitemId: 'components.planning.modal.profile',
      startDate: 'components.planning.modal.start-date',
      startTime: 'components.planning.modal.start-time',
      endDate: 'components.planning.modal.end-date',
      endTime: 'components.planning.modal.end-time'
    }[name]
  )

function errorText(name: FieldName, errors: readonly unknown[]): string {
  const first = errors[0] as { message?: string } | string | undefined
  const code = typeof first === 'string' ? first : first?.message
  if (!code) return ''
  const field = fieldLabel(name)
  if (code === 'required') return t('components.form.validation.required', { field })
  return t('components.form.validation.invalid-value', { field })
}

const describedBy = (name: FieldName, meta: FieldMeta) =>
  [showsError(meta) && errorId(name), apiError && apiErrorId].filter(Boolean).join(' ') || undefined

const isCreate = computed(() => mode === 'create')
const locked = (name: DateFieldName) =>
  readonly || (startLocked && (name === 'startDate' || name === 'startTime'))

const dateFields: { name: DateFieldName; type: 'date' | 'time' }[] = [
  { name: 'startDate', type: 'date' },
  { name: 'startTime', type: 'time' },
  { name: 'endDate', type: 'date' },
  { name: 'endTime', type: 'time' }
]

const stateNote = computed(() => {
  if (isCreate.value) return movedToNow ? t('components.planning.modal.moved-to-now') : ''
  if (readonly) return t('components.planning.modal.finished')
  if (startLocked) return t('components.planning.modal.started')
  return ''
})
</script>

<template>
  <Modal
    :open="open"
    :size="step?.bookings.length ? '5xl' : 'lg'"
    :title="step ? step.title : t(`components.planning.modal.${mode}-title`)"
    :description="isCreate ? t('components.planning.modal.create-description') : cardName"
    @close="emit('close')"
  >
    <form
      v-show="!step"
      :id="formId"
      ref="formElement"
      data-slot="planning-event-form"
      class="grid grid-cols-1 gap-4 pt-2 pb-4 sm:grid-cols-2"
      novalidate
      @submit.prevent.stop="onSubmit"
    >
      <form.Field v-slot="{ field }" name="cardId">
        <Field class="sm:col-span-2" :data-invalid="showsError(field.state.meta)">
          <FieldLabel :for="inputId('cardId')" :required="isCreate">
            {{ fieldLabel('cardId') }}
          </FieldLabel>
          <Select
            :model-value="field.state.value"
            :disabled="!isCreate"
            @update:model-value="
              (value) => {
                field.handleChange(String(value ?? ''))
                onCardChange(String(value ?? ''))
              }
            "
          >
            <SelectTrigger
              :id="inputId('cardId')"
              :aria-invalid="showsError(field.state.meta)"
              :aria-describedby="describedBy('cardId', field.state.meta)"
              :class="showsError(field.state.meta) && 'border-error-600'"
              @blur="field.handleBlur"
            >
              <SelectValue :placeholder="t('components.planning.modal.select-card')" />
            </SelectTrigger>
            <SelectContent>
              <SelectGroup>
                <SelectItem v-for="card in cards" :key="card.id" :value="card.id">
                  {{ card.name }}
                </SelectItem>
              </SelectGroup>
            </SelectContent>
          </Select>
          <FieldError
            v-if="showsError(field.state.meta)"
            :id="errorId('cardId')"
            :errors="[errorText('cardId', field.state.meta.errors)]"
          />
        </Field>
      </form.Field>
      <form.Field v-slot="{ field }" name="subitemId">
        <Field class="sm:col-span-2" :data-invalid="showsError(field.state.meta)">
          <FieldLabel :for="inputId('subitemId')" :required="isCreate">
            {{ fieldLabel('subitemId') }}
          </FieldLabel>
          <Select
            :model-value="field.state.value"
            :disabled="!isCreate || profiles.length === 0"
            @update:model-value="(value) => field.handleChange(String(value ?? ''))"
          >
            <SelectTrigger
              :id="inputId('subitemId')"
              :aria-invalid="showsError(field.state.meta)"
              :aria-describedby="describedBy('subitemId', field.state.meta)"
              :class="showsError(field.state.meta) && 'border-error-600'"
              @blur="field.handleBlur"
            >
              <SelectValue :placeholder="t('components.planning.modal.select-profile')" />
            </SelectTrigger>
            <SelectContent>
              <SelectGroup>
                <SelectItem v-for="profile in profiles" :key="profile" :value="profile">
                  {{ profile }}
                </SelectItem>
              </SelectGroup>
            </SelectContent>
          </Select>
          <FieldError
            v-if="showsError(field.state.meta)"
            :id="errorId('subitemId')"
            :errors="[errorText('subitemId', field.state.meta.errors)]"
          />
        </Field>
      </form.Field>
      <form.Field v-for="item in dateFields" :key="item.name" v-slot="{ field }" :name="item.name">
        <Field :data-invalid="showsError(field.state.meta)">
          <FieldLabel :for="inputId(item.name)" :required="!locked(item.name)">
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
              :disabled="locked(item.name)"
              :aria-required="!locked(item.name)"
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
        v-if="stateNote"
        variant="warning"
        role="status"
        data-slot="planning-state-note"
        class="sm:col-span-2"
      >
        <TriangleAlert class="size-5 text-warning-600" aria-hidden="true" />
        <AlertDescription class="text-warning-900">{{ stateNote }}</AlertDescription>
      </Alert>
      <p
        v-if="!isCreate && bookingsCount"
        data-slot="planning-bookings-count"
        class="text-sm text-gray-warm-600 sm:col-span-2"
      >
        {{ t('components.planning.modal.bookings', { count: bookingsCount }) }}
      </p>
    </form>
    <div v-if="step" data-slot="planning-confirm-step" class="flex flex-col gap-4 pt-2 pb-4">
      <p v-if="step.description" class="text-sm text-gray-warm-700">{{ step.description }}</p>
      <Alert
        :variant="step.alert.variant"
        data-slot="planning-confirm-alert"
        class="[&>svg]:top-[calc(50%-20px)]"
      >
        <TriangleAlert
          v-if="step.alert.variant === 'warning'"
          class="size-5 text-warning-600"
          aria-hidden="true"
        />
        <CircleAlert v-else class="size-5 text-error-600" aria-hidden="true" />
        <AlertDescription
          :class="step.alert.variant === 'warning' ? 'text-warning-900' : 'text-error-700'"
        >
          {{ step.alert.text }}
        </AlertDescription>
      </Alert>
      <PlanningBookingsTable v-if="step.bookings.length" :bookings="step.bookings" />
    </div>
    <Alert
      v-if="apiError"
      :id="apiErrorId"
      variant="destructive"
      data-slot="planning-api-error"
      class="mb-4"
    >
      <CircleAlert class="size-5 text-error-600" aria-hidden="true" />
      <AlertDescription class="text-error-700">{{ apiError }}</AlertDescription>
    </Alert>
    <template #footer>
      <div v-if="step" class="flex w-full justify-end gap-2">
        <Button hierarchy="secondary-gray" :disabled="deleting || submitting" @click="emit('back')">
          {{ t('components.planning.modal.back') }}
        </Button>
        <Button
          :hierarchy="step.danger ? 'destructive' : 'primary'"
          :disabled="deleting || submitting"
          :aria-busy="deleting || submitting"
          @click="emit('confirm')"
        >
          {{ step.action }}
        </Button>
      </div>
      <div v-else class="flex w-full items-center justify-between gap-2">
        <Button
          v-if="!isCreate"
          hierarchy="destructive"
          data-slot="planning-delete"
          :disabled="deleting"
          :aria-busy="deleting"
          @click="emit('delete')"
        >
          {{ t('components.planning.modal.delete') }}
        </Button>
        <div class="ml-auto flex gap-2">
          <Button hierarchy="secondary-gray" @click="emit('close')">
            {{ t('components.planning.modal.cancel') }}
          </Button>
          <Button
            v-if="!readonly"
            hierarchy="primary"
            type="submit"
            :form="formId"
            :disabled="submitting"
            :aria-busy="submitting"
          >
            {{
              t(isCreate ? 'components.planning.modal.create' : 'components.planning.modal.save')
            }}
          </Button>
        </div>
      </div>
    </template>
  </Modal>
</template>

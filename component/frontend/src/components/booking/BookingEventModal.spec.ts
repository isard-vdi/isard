import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'

import { i18n } from '@/lib/i18n'
import type { BookingEventDraft } from '@/lib/booking/schema'
import BookingEventModal from './BookingEventModal.vue'

afterEach(() => document.body.replaceChildren())
enableAutoUnmount(afterEach)

const draft: BookingEventDraft = {
  title: '',
  startDate: '2099-01-01',
  startTime: '10:00',
  endDate: '2099-01-01',
  endTime: '11:00'
}

async function mountModal(props: Partial<InstanceType<typeof BookingEventModal>['$props']> = {}) {
  const wrapper = mount(BookingEventModal, {
    props: { open: true, draft, ...props },
    // Its tooltip needs the provider the app wraps everything in.
    global: { plugins: [i18n], stubs: { CopyIcon: true } },
    attachTo: document.body
  })
  await flushPromises()
  return wrapper
}

function present<T>(value: T | null | undefined, what: string): T {
  if (value == null) throw new Error(`missing ${what}`)
  return value
}

const dialog = () => present(document.querySelector<HTMLElement>('[role="dialog"]'), 'dialog')
const form = () => present(dialog().querySelector<HTMLFormElement>('form'), 'form')

function inputLabelled(text: string): HTMLInputElement {
  const label = Array.from(dialog().querySelectorAll('label')).find((candidate) =>
    candidate.textContent?.trim().startsWith(text)
  )
  if (!label) throw new Error(`no label "${text}"`)
  const input = document.getElementById(label.htmlFor)
  if (!(input instanceof HTMLInputElement)) throw new Error(`label "${text}" names no input`)
  return input
}

async function type(input: HTMLInputElement, value: string) {
  input.value = value
  input.dispatchEvent(new Event('input'))
  input.dispatchEvent(new Event('blur'))
  await flushPromises()
}

async function submit() {
  form().dispatchEvent(new Event('submit', { cancelable: true }))
  await flushPromises()
}

const describedText = (input: HTMLElement) =>
  (input.getAttribute('aria-describedby') ?? '')
    .split(' ')
    .filter(Boolean)
    .map((id) => document.getElementById(id)?.textContent?.trim())
    .join(' ')

describe('BookingEventModal', () => {
  beforeEach(() => {
    i18n.global.locale.value = 'en-US'
  })

  it('is a dialog named after its title', async () => {
    await mountModal()

    const titleId = dialog().getAttribute('aria-labelledby')
    expect(document.getElementById(present(titleId, 'title id'))?.textContent?.trim()).toBe(
      'Add booking'
    )
  })

  it('names the close button', async () => {
    await mountModal()

    const close = Array.from(dialog().querySelectorAll('button')).find(
      (button) => button.getAttribute('aria-label') === 'Close'
    )
    expect(close).toBeDefined()
  })

  it('labels every field and fills it from the draft', async () => {
    await mountModal()

    expect(inputLabelled('Title').value).toBe('')
    expect(inputLabelled('Start date').value).toBe('2099-01-01')
    expect(inputLabelled('Start time').value).toBe('10:00')
    expect(inputLabelled('End date').value).toBe('2099-01-01')
    expect(inputLabelled('End time').value).toBe('11:00')
    for (const label of ['Start date', 'Start time', 'End date', 'End time']) {
      expect(inputLabelled(label).getAttribute('aria-required')).toBe('true')
    }
    expect(inputLabelled('Title').getAttribute('aria-required')).toBeNull()
  })

  it('emits the corrected dates on submit', async () => {
    const wrapper = await mountModal()

    await type(inputLabelled('Title'), 'Render')
    await type(inputLabelled('End time'), '12:30')
    await submit()

    expect(wrapper.emitted('submit')).toEqual([[{ ...draft, title: 'Render', endTime: '12:30' }]])
  })

  it('does not accept an end before the start, and says why on the field', async () => {
    const wrapper = await mountModal()

    await type(inputLabelled('End date'), '2098-12-31')
    await submit()

    expect(wrapper.emitted('submit')).toBeUndefined()
    const end = inputLabelled('End date')
    expect(end.getAttribute('aria-invalid')).toBe('true')
    expect(describedText(end)).toBe("The booking end time can't be before the start time")
    expect(dialog().querySelector('[role="alert"]')?.textContent?.trim()).toBe(
      "The booking end time can't be before the start time"
    )
  })

  it('moves the focus to the first wrong field when submit fails', async () => {
    await mountModal({ draft: { ...draft, endTime: '09:00' } })

    await submit()

    expect(document.activeElement).toBe(inputLabelled('End date'))
  })

  it('shows no errors before the user touches a field', async () => {
    await mountModal({ draft: { ...draft, endTime: '09:00' } })

    expect(dialog().querySelector('[aria-invalid="true"]')).toBeNull()
    expect(dialog().querySelector('[role="alert"]')).toBeNull()
  })

  it('announces the API error and ties it to the fields', async () => {
    await mountModal({ apiError: 'The booking does not fit in requested date' })

    const alert = present(dialog().querySelector('[data-slot="booking-api-error"]'), 'API error')
    expect(alert.getAttribute('role')).toBe('alert')
    expect(describedText(inputLabelled('Start date'))).toBe(
      'The booking does not fit in requested date'
    )
  })

  it('warns when the range overlaps a slot another booking could be displaced from', async () => {
    await mountModal({
      overridableWindows: [
        { start: new Date('2099-01-01T09:00'), end: new Date('2099-01-01T10:30') }
      ]
    })

    const warning = present(
      dialog().querySelector('[data-slot="booking-overridable-warning"]'),
      'warning'
    )
    expect(warning.getAttribute('role')).toBe('status')
    expect(warning.textContent).toContain('lower priority')
  })

  it('follows the times of the form when it warns', async () => {
    await mountModal({
      overridableWindows: [
        { start: new Date('2099-01-01T12:00'), end: new Date('2099-01-01T13:00') }
      ]
    })
    expect(dialog().querySelector('[data-slot="booking-overridable-warning"]')).toBeNull()

    await type(inputLabelled('Start time'), '12:30')
    await type(inputLabelled('End time'), '12:45')

    expect(dialog().querySelector('[data-slot="booking-overridable-warning"]')).not.toBeNull()
  })

  it('blocks a second submit while the first is in flight', async () => {
    await mountModal({ submitting: true })

    const button = present(
      dialog().querySelector<HTMLButtonElement>('button[type="submit"]'),
      'submit'
    )
    expect(button.disabled).toBe(true)
    expect(button.getAttribute('aria-busy')).toBe('true')
  })

  it('emits close from the cancel button', async () => {
    const wrapper = await mountModal()

    const cancel = present(
      Array.from(dialog().querySelectorAll('button')).find(
        (button) => button.textContent?.trim() === 'Cancel'
      ),
      'cancel'
    )
    cancel.click()

    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  describe('booking id', () => {
    const idRow = () => document.querySelector('[data-slot="booking-id"]')
    const pressShortcut = async () => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'I', ctrlKey: true, altKey: true }))
      await flushPromises()
    }

    it('shows on Ctrl+Alt+I, hides on pressing it again', async () => {
      await mountModal({ mode: 'details', bookingId: 'bk1' })
      expect(idRow()).toBeNull()

      await pressShortcut()
      expect(idRow()?.textContent).toContain('bk1')

      await pressShortcut()
      expect(idRow()).toBeNull()
    })

    it('is hidden again when the modal opens next', async () => {
      const wrapper = await mountModal({ mode: 'edit', bookingId: 'bk1' })
      await pressShortcut()
      expect(idRow()).not.toBeNull()

      await wrapper.setProps({ open: false })
      await wrapper.setProps({ open: true })
      await flushPromises()

      expect(idRow()).toBeNull()
    })

    it('has nothing to show when creating', async () => {
      await mountModal()

      await pressShortcut()

      expect(idRow()).toBeNull()
    })

    it('ignores the shortcut while closed', async () => {
      const wrapper = await mountModal({ mode: 'details', bookingId: 'bk1', open: false })

      await pressShortcut()
      await wrapper.setProps({ open: true })
      await flushPromises()

      expect(idRow()).toBeNull()
    })
  })

  describe('details mode', () => {
    const booking = { ...draft, title: 'Render' }
    const button = (text: string) =>
      present(
        Array.from(dialog().querySelectorAll('button')).find(
          (candidate) => candidate.textContent?.trim() === text
        ),
        `button ${text}`
      )

    it('shows the same fields as the create modal, read only', async () => {
      await mountModal({ mode: 'details', draft: booking })

      expect(inputLabelled('Title').value).toBe('Render')
      expect(inputLabelled('Start date').value).toBe('2099-01-01')
      expect(inputLabelled('Start time').value).toBe('10:00')
      expect(inputLabelled('End date').value).toBe('2099-01-01')
      expect(inputLabelled('End time').value).toBe('11:00')
      for (const label of ['Title', 'Start date', 'Start time', 'End date', 'End time']) {
        expect(inputLabelled(label).readOnly).toBe(true)
      }
    })

    it('is named Booking and offers cancel and delete instead of add', async () => {
      await mountModal({ mode: 'details', draft: booking })

      const titleId = dialog().getAttribute('aria-labelledby')
      expect(document.getElementById(present(titleId, 'title id'))?.textContent?.trim()).toBe(
        'Booking'
      )
      const labels = Array.from(dialog().querySelectorAll('button')).map((b) =>
        b.textContent?.trim()
      )
      expect(labels).toContain('Cancel')
      expect(labels).toContain('Delete')
      expect(labels).not.toContain('Add booking')
    })

    it('emits delete from the delete button', async () => {
      const wrapper = await mountModal({ mode: 'details', draft: booking })

      button('Delete').click()
      await flushPromises()

      expect(wrapper.emitted('delete')).toHaveLength(1)
      expect(wrapper.emitted('submit')).toBeUndefined()
    })

    it('emits close from cancel without deleting', async () => {
      const wrapper = await mountModal({ mode: 'details', draft: booking })

      button('Cancel').click()
      await flushPromises()

      expect(wrapper.emitted('close')).toHaveLength(1)
      expect(wrapper.emitted('delete')).toBeUndefined()
    })

    it('disables delete while deleting', async () => {
      await mountModal({ mode: 'details', draft: booking, deleting: true })

      expect(button('Delete').disabled).toBe(true)
    })

    it('shows no validation error for a booking already in the past', async () => {
      await mountModal({
        mode: 'details',
        draft: { ...booking, startDate: '2000-01-01', endDate: '2000-01-01' }
      })

      inputLabelled('Start date').dispatchEvent(new Event('blur'))
      await flushPromises()

      expect(dialog().querySelector('[aria-invalid="true"]')).toBeNull()
    })

    it('announces the API error', async () => {
      await mountModal({ mode: 'details', draft: booking, apiError: 'Not allowed' })

      expect(dialog().querySelector('[role="alert"]')?.textContent?.trim()).toBe('Not allowed')
    })

    it('says a locked booking can only be deleted', async () => {
      await mountModal({ mode: 'details', draft: booking, locked: true })

      expect(dialog().querySelector('[data-slot="booking-locked"]')?.textContent?.trim()).toBe(
        'This booking has started, or starts too soon to change. It can only be deleted.'
      )
    })

    it('says nothing about changing it unless the booking is locked', async () => {
      await mountModal({ mode: 'details', draft: booking })

      expect(dialog().querySelector('[data-slot="booking-locked"]')).toBeNull()
    })
  })

  describe('edit mode', () => {
    const booking = { ...draft, title: 'Render' }
    const button = (text: string) =>
      present(
        Array.from(dialog().querySelectorAll('button')).find(
          (candidate) => candidate.textContent?.trim() === text
        ),
        `button ${text}`
      )
    const labels = () =>
      Array.from(dialog().querySelectorAll('button'))
        .map((b) => b.textContent?.trim())
        .filter(Boolean)

    it('is named Booking, with editable fields', async () => {
      await mountModal({ mode: 'edit', draft: booking })

      const titleId = dialog().getAttribute('aria-labelledby')
      expect(document.getElementById(present(titleId, 'title id'))?.textContent?.trim()).toBe(
        'Booking'
      )
      for (const label of ['Title', 'Start date', 'Start time', 'End date', 'End time']) {
        expect(inputLabelled(label).readOnly).toBe(false)
      }
      expect(labels()).toEqual(['Delete', 'Cancel', 'Save'])
      expect(dialog().querySelector('[data-slot="booking-locked"]')).toBeNull()
    })

    it('emits the changed fields on save', async () => {
      const wrapper = await mountModal({ mode: 'edit', draft: booking })

      await type(inputLabelled('End time'), '12:00')
      await submit()

      expect(wrapper.emitted('submit')).toEqual([[{ ...booking, endTime: '12:00' }]])
    })

    it('emits delete from the delete button', async () => {
      const wrapper = await mountModal({ mode: 'edit', draft: booking })

      button('Delete').click()
      await flushPromises()

      expect(wrapper.emitted('delete')).toHaveLength(1)
    })

    it('warns when the new range overlaps a slot another booking could be displaced from', async () => {
      await mountModal({
        mode: 'edit',
        draft: booking,
        overridableWindows: [
          { start: new Date('2099-01-01T10:30'), end: new Date('2099-01-01T12:00') }
        ]
      })

      expect(dialog().querySelector('[data-slot="booking-overridable-warning"]')).not.toBeNull()
    })
  })

  describe('confirm step', () => {
    const step = {
      title: 'Change this booking?',
      description: 'The booking will run from A to B.',
      action: 'Change booking'
    }
    const button = (text: string) =>
      present(
        Array.from(dialog().querySelectorAll('button')).find(
          (candidate) => candidate.textContent?.trim() === text
        ),
        `button ${text}`
      )

    it('replaces the form with the question, named after it', async () => {
      await mountModal({ mode: 'edit', draft, step })

      const titleId = dialog().getAttribute('aria-labelledby')
      expect(document.getElementById(present(titleId, 'title id'))?.textContent?.trim()).toBe(
        'Change this booking?'
      )
      expect(form().style.display).toBe('none')
      expect(describedText(dialog())).toBe('The booking will run from A to B.')
      expect(dialog().querySelector('[data-slot="booking-confirm-alert"]')).toBeNull()
    })

    it('shows the alert of the step', async () => {
      await mountModal({
        mode: 'edit',
        draft,
        step: { ...step, alert: { variant: 'warning', text: 'Careful' } }
      })

      expect(
        dialog().querySelector('[data-slot="booking-confirm-alert"]')?.textContent?.trim()
      ).toBe('Careful')
    })

    it('emits back and confirm from its buttons', async () => {
      const wrapper = await mountModal({ mode: 'edit', draft, step })

      button('Back').click()
      button('Change booking').click()
      await flushPromises()

      expect(wrapper.emitted('back')).toHaveLength(1)
      expect(wrapper.emitted('confirm')).toHaveLength(1)
      expect(wrapper.emitted('submit')).toBeUndefined()
    })

    it('disables its buttons while the change is saved', async () => {
      await mountModal({ mode: 'edit', draft, step, submitting: true })

      expect(button('Back').disabled).toBe(true)
      expect(button('Change booking').disabled).toBe(true)
    })

    it('shows the notice in the step too', async () => {
      await mountModal({ mode: 'edit', draft, step, notice: 'The start was moved' })

      const notice = dialog().querySelector('[data-slot="booking-start-adjusted"]')
      expect(notice?.textContent?.trim()).toBe('The start was moved')
      expect(notice?.closest('form')).toBeNull()
    })

    it("shows the API's reason", async () => {
      await mountModal({ mode: 'edit', draft, step, apiError: 'Does not fit' })

      expect(dialog().querySelector('[role="alert"]')?.textContent?.trim()).toBe('Does not fit')
    })

    it('stops a retry and drops its warning once the change is refused', async () => {
      await mountModal({
        mode: 'edit',
        draft,
        step: { ...step, alert: { variant: 'warning', text: 'Careful' } },
        apiError: 'Does not fit'
      })

      expect(dialog().querySelector('[data-slot="booking-confirm-alert"]')).toBeNull()
      expect(button('Change booking').disabled).toBe(true)
      expect(button('Back').disabled).toBe(false)
    })
  })
})

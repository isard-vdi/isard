import { describe, expect, it } from 'vitest'

import {
  UNUSABLE_TEMPLATE_STATUSES,
  isTemplateBeingCreated,
  isTemplateFailed,
  isTemplateNotReady,
  templateProgressPercent,
  templateStatus,
  withoutTemplatesBeingCreated
} from './status'

// Drives the deployment/desktop template selector: a not-ready template must
// not be selectable.
describe('isTemplateNotReady', () => {
  it.each(['CreatingTemplate', 'Failed', 'Maintenance', 'DownloadStarting', 'Downloading'])(
    'blocks selecting a %s template',
    (status) => {
      expect(isTemplateNotReady({ status })).toBe(true)
    }
  )

  it.each(['Stopped', 'Started'])('allows selecting a %s template', (status) => {
    expect(isTemplateNotReady({ status })).toBe(false)
  })
})

describe('UNUSABLE_TEMPLATE_STATUSES', () => {
  it('is exactly the five not-ready statuses the backend rejects', () => {
    expect([...UNUSABLE_TEMPLATE_STATUSES].sort()).toEqual(
      ['CreatingTemplate', 'DownloadStarting', 'Downloading', 'Failed', 'Maintenance'].sort()
    )
  })

  it('still covers the plain failed case (superset of isTemplateFailed)', () => {
    expect(isTemplateFailed({ status: 'Failed' })).toBe(true)
    expect(isTemplateNotReady({ status: 'Failed' })).toBe(true)
  })
})

describe('templateStatus while creating', () => {
  it("a template being created is 'creating' even when hidden", () => {
    expect(templateStatus({ status: 'CreatingTemplate', enabled: false }, true)).toBe('creating')
  })
})

describe('templateProgressPercent', () => {
  it('returns total_percent or 0', () => {
    expect(templateProgressPercent({ total_percent: 42 })).toBe(42)
    expect(templateProgressPercent(undefined)).toBe(0)
    expect(templateProgressPercent({})).toBe(0)
  })
})

// Shared templates are listed without the ones still being created.
describe('withoutTemplatesBeingCreated', () => {
  it('flags only CreatingTemplate as being created', () => {
    expect(isTemplateBeingCreated({ status: 'CreatingTemplate' })).toBe(true)
    for (const status of ['Stopped', 'Failed', 'Downloading', 'Maintenance', undefined]) {
      expect(isTemplateBeingCreated({ status })).toBe(false)
    }
  })

  it('drops CreatingTemplate rows and keeps the rest in order', () => {
    const rows = [
      { id: 'creating', status: 'CreatingTemplate' },
      { id: 'stopped', status: 'Stopped' },
      { id: 'failed', status: 'Failed' },
      { id: 'downloading', status: 'Downloading' },
      { id: 'legacy' }
    ]
    expect(withoutTemplatesBeingCreated(rows).map((row) => row.id)).toEqual([
      'stopped',
      'failed',
      'downloading',
      'legacy'
    ])
  })

  it('returns an empty list when every row is being created', () => {
    expect(withoutTemplatesBeingCreated([{ status: 'CreatingTemplate' }])).toEqual([])
  })
})

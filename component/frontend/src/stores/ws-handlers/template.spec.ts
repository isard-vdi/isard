import { QueryClient } from '@tanstack/vue-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/gen/oas/apiv4/@tanstack/vue-query.gen', () => ({
  getUserTemplatesOptions: () => ({ queryKey: [{ _id: 'getUserTemplates' }] })
}))

import { templateEventHandlers } from './template'

const KEY = [{ _id: 'getUserTemplates' }]

let queryClient: QueryClient

beforeEach(() => {
  queryClient = new QueryClient()
})

const templates = () => {
  const data = queryClient.getQueryData(KEY) as { templates: Record<string, unknown>[] } | undefined
  if (!data) throw new Error('templates cache is empty')
  return data.templates
}

describe('template_add', () => {
  it('inserts the row into a loaded list', () => {
    queryClient.setQueryData(KEY, { templates: [{ id: 't1', name: 'one' }] })

    templateEventHandlers.template_add(
      queryClient,
      JSON.stringify({ id: 't2', name: 'two', status: 'CreatingTemplate' })
    )

    expect(templates()).toHaveLength(2)
    expect(templates().map((t) => t.id)).toContain('t2')
  })

  it('on an empty cache marks the query stale', () => {
    const setDefaults = vi.spyOn(queryClient, 'setQueryDefaults')

    templateEventHandlers.template_add(queryClient, JSON.stringify({ id: 't1', name: 'one' }))

    expect(setDefaults).toHaveBeenCalledWith(KEY, { staleTime: 0 })
  })
})

describe('template_progress', () => {
  it('updates only the progress of that row', () => {
    queryClient.setQueryData(KEY, {
      templates: [
        { id: 't1', name: 'one', progress: { total_percent: 10 } },
        { id: 't2', name: 'two' }
      ]
    })

    templateEventHandlers.template_progress(
      queryClient,
      JSON.stringify({ id: 't1', progress: { total_percent: 60 } })
    )

    expect(templates().find((t) => t.id === 't1')).toEqual({
      id: 't1',
      name: 'one',
      progress: { total_percent: 60 }
    })
    expect(templates().find((t) => t.id === 't2')).toEqual({ id: 't2', name: 'two' })
  })
})

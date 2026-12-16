import { describe, expect, it } from 'vitest'

import {
  getRecycleBinBulkDesktopNames,
  getRecycleBinItemIcon,
  getRecycleBinItemName
} from './recycle-bin'

const t = (key: string, params?: object) =>
  params ? `t:${key}:${JSON.stringify(params)}` : `t:${key}`

describe('getRecycleBinItemIcon', () => {
  it.each([
    ['desktop', 'monitor-02'],
    ['desktops', 'monitor-02'],
    ['deployment', 'layout-alt-04'],
    ['template', 'colors'],
    ['storage', 'save-02'],
    ['bulk', 'layers-three-01'],
    ['user', 'colors']
  ])('%s -> %s', (type, icon) => {
    expect(getRecycleBinItemIcon(type)).toBe(icon)
  })
})

describe('getRecycleBinItemName', () => {
  it('keeps the stored name', () => {
    expect(getRecycleBinItemName({ item_type: 'desktop', item_name: 'pc' }, t)).toBe('pc')
  })

  it('names a bulk entry without item_name', () => {
    expect(getRecycleBinItemName({ item_type: 'bulk', item_name: null }, t)).toBe(
      't:views.recycle-bin.bulk-name'
    )
  })

  it('stays empty for other nameless entries and missing entries', () => {
    expect(getRecycleBinItemName({ item_type: 'desktop', item_name: null }, t)).toBe('')
    expect(getRecycleBinItemName(undefined, t)).toBe('')
  })
})

describe('bulk entries named after their desktops', () => {
  const listed = (names: string[]) => ({ item_type: 'bulk', item_name: null, desktop_names: names })
  const detailed = (names: string[]) => ({
    item_type: 'bulk',
    item_name: null,
    desktops: names.map((name) => ({ id: `id-${name}`, name }))
  })

  it.each([
    ['listing', listed],
    ['detail', detailed]
  ])('joins one or two names (%s)', (_, build) => {
    expect(getRecycleBinItemName(build(['a']), t)).toBe('a')
    expect(getRecycleBinItemName(build(['a', 'b']), t)).toBe('a, b')
  })

  it.each([
    ['listing', listed],
    ['detail', detailed]
  ])('collapses past two names (%s)', (_, build) => {
    expect(getRecycleBinItemName(build(['a', 'b', 'c', 'd', 'e']), t)).toBe(
      't:views.recycle-bin.bulk-name-more:{"names":"a, b","count":3}'
    )
  })

  it('falls back to the fixed name when no desktop name is known', () => {
    expect(getRecycleBinItemName(listed([]), t)).toBe('t:views.recycle-bin.bulk-name')
    expect(getRecycleBinItemName({ item_type: 'bulk', desktops: 4 }, t)).toBe(
      't:views.recycle-bin.bulk-name'
    )
  })

  it('falls back to the desktop id when a desktop has no name', () => {
    expect(
      getRecycleBinBulkDesktopNames({ item_type: 'bulk', desktops: [{ id: 'abc', name: null }] })
    ).toEqual(['abc'])
  })

  it('returns no names for entries that are not bulk', () => {
    expect(getRecycleBinBulkDesktopNames({ item_type: 'desktop', desktop_names: ['a'] })).toEqual(
      []
    )
  })

  it('shows the desktop icon for a bulk of one desktop and the layers icon otherwise', () => {
    expect(getRecycleBinItemIcon(listed(['a']))).toBe('monitor-02')
    expect(getRecycleBinItemIcon(listed(['a', 'b']))).toBe('layers-three-01')
    expect(getRecycleBinItemIcon(listed([]))).toBe('layers-three-01')
    expect(getRecycleBinItemIcon({ item_type: 'template' })).toBe('colors')
  })
})

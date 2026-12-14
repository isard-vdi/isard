import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { BOOKING_ITEM_COLORS, bookingColorIndex, bookingItemColor } from './item-color'

describe('bookingItemColor', () => {
  it('gives the same colour to the same id', () => {
    expect(bookingItemColor('a1b2')).toBe(bookingItemColor('a1b2'))
  })

  it('stays inside the palette', () => {
    for (let i = 0; i < 200; i++) {
      const index = bookingColorIndex(`desktop-${i}`)
      expect(index).toBeGreaterThanOrEqual(0)
      expect(index).toBeLessThan(BOOKING_ITEM_COLORS.length)
    }
  })

  it('uses every colour of the palette across many ids', () => {
    const used = new Set(Array.from({ length: 200 }, (_, i) => bookingColorIndex(`id-${i}`)))
    expect(used.size).toBe(BOOKING_ITEM_COLORS.length)
  })

  it('pairs each card with its own swatch', () => {
    BOOKING_ITEM_COLORS.forEach((color, i) => {
      expect(color.card).toContain(`booking-${i + 1}-bg`)
      expect(color.swatch).toBe(`bg-booking-${i + 1}-border`)
    })
  })

  it('never takes a colour of the desktop kinds', () => {
    const css = readFileSync(resolve(process.cwd(), 'src/assets/index.css'), 'utf8')
    const tokens = css.split('\n').filter((line) => /^\s*--booking-\d/.test(line))
    expect(tokens).toHaveLength(BOOKING_ITEM_COLORS.length * 4)
    for (const token of tokens) expect(token).not.toMatch(/--secondary-/)
  })
})

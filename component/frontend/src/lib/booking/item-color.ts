export interface BookingItemColor {
  /** Classes for a calendar card: pale fill, 4px edge, thin border and dark text. */
  card: string
  /** Solid dot that tells the item's colour apart in legends and headings. */
  swatch: string
}

// The thin border takes the tone of the text: it keeps apart cards that touch or overlap.
const CARD_BORDER = 'border border-l-4 border-current/25'

// Whole class names, so Tailwind finds them. The tokens in index.css are checked for AA contrast.
export const BOOKING_ITEM_COLORS: readonly BookingItemColor[] = [
  {
    card: `${CARD_BORDER} border-l-booking-1-border bg-booking-1-bg text-booking-1-text hover:bg-booking-1-hover`,
    swatch: 'bg-booking-1-border'
  },
  {
    card: `${CARD_BORDER} border-l-booking-2-border bg-booking-2-bg text-booking-2-text hover:bg-booking-2-hover`,
    swatch: 'bg-booking-2-border'
  },
  {
    card: `${CARD_BORDER} border-l-booking-3-border bg-booking-3-bg text-booking-3-text hover:bg-booking-3-hover`,
    swatch: 'bg-booking-3-border'
  },
  {
    card: `${CARD_BORDER} border-l-booking-4-border bg-booking-4-bg text-booking-4-text hover:bg-booking-4-hover`,
    swatch: 'bg-booking-4-border'
  },
  {
    card: `${CARD_BORDER} border-l-booking-5-border bg-booking-5-bg text-booking-5-text hover:bg-booking-5-hover`,
    swatch: 'bg-booking-5-border'
  },
  {
    card: `${CARD_BORDER} border-l-booking-6-border bg-booking-6-bg text-booking-6-text hover:bg-booking-6-hover`,
    swatch: 'bg-booking-6-border'
  },
  {
    card: `${CARD_BORDER} border-l-booking-7-border bg-booking-7-bg text-booking-7-text hover:bg-booking-7-hover`,
    swatch: 'bg-booking-7-border'
  }
]

/** FNV-1a: the same id gets the same colour in every view and on every visit. */
export function bookingColorIndex(itemId: string): number {
  let hash = 0x811c9dc5
  for (let i = 0; i < itemId.length; i++) {
    hash = Math.imul(hash ^ itemId.charCodeAt(i), 0x01000193) >>> 0
  }
  return hash % BOOKING_ITEM_COLORS.length
}

export const bookingItemColor = (itemId: string): BookingItemColor =>
  BOOKING_ITEM_COLORS[bookingColorIndex(itemId)]!

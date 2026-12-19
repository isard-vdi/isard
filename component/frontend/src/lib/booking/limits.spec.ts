import { describe, expect, it } from 'vitest'

import { durationParts, isUnlimitedItems, isUnlimitedTime } from './limits'

describe('durationParts', () => {
  it.each([
    [0, [['minutes', 0]]],
    [45, [['minutes', 45]]],
    [120, [['hours', 2]]],
    [
      90,
      [
        ['hours', 1],
        ['minutes', 30]
      ]
    ],
    [2880, [['days', 2]]],
    [
      1505,
      [
        ['days', 1],
        ['hours', 1],
        ['minutes', 5]
      ]
    ]
  ])('splits %i minutes', (minutes, expected) => {
    expect(durationParts(minutes).map(({ unit, count }) => [unit, count])).toEqual(expected)
  })
})

describe('unlimited maximums', () => {
  it('takes a year or more as no time limit', () => {
    expect([0, 120, 525599, 525600, 999999].map(isUnlimitedTime)).toEqual([
      false,
      false,
      false,
      true,
      true
    ])
  })

  it('takes 9999 bookings or more as no limit', () => {
    expect([0, 2, 9998, 9999, 999999].map(isUnlimitedItems)).toEqual([
      false,
      false,
      false,
      true,
      true
    ])
  })
})

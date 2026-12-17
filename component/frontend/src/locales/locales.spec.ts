import { describe, expect, it } from 'vitest'

const locales = import.meta.glob<Record<string, unknown>>('./*.json', {
  eager: true,
  import: 'default'
})
const enUS = locales['./en-US.json']

const lookup = (messages: unknown, key: string) =>
  key
    .split('.')
    .reduce<unknown>(
      (node, part) =>
        node && typeof node === 'object' ? (node as Record<string, unknown>)[part] : undefined,
      messages
    )

function* linkedKeys(node: unknown, path: string[] = []): Generator<[string, string]> {
  if (typeof node === 'string') {
    for (const match of node.matchAll(/@(?:\.\w+)?:\{?'?([\w.-]+)/g)) {
      yield [path.join('.'), match[1].replace(/\.$/, '')]
    }
  } else if (node && typeof node === 'object') {
    for (const [key, value] of Object.entries(node)) {
      yield* linkedKeys(value, [...path, key])
    }
  }
}

describe('locale linked messages', () => {
  it.each(Object.keys(locales))('%s only links to keys that exist', (file) => {
    const messages = locales[file]
    const broken = [...linkedKeys(messages)]
      .filter(([, target]) => lookup(messages, target) === undefined)
      .filter(([, target]) => lookup(enUS, target) === undefined)
      .map(([key, target]) => `${key} -> ${target}`)

    expect(broken).toEqual([])
  })
})

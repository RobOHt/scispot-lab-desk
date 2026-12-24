import { writeFileSync } from 'node:fs'
import { expect, test } from 'vitest'
import type { Row } from './api'
import { makeMessyFiles } from './messy'

const rows: Row[] = Array.from({ length: 12 }, (_, i) => ({
  rowId: `S-${200 + i}`, version: 1, changedBy: '', changedAt: '',
  fields: { Name: `Mouse ${i}`, Type: ['Blood', 'Plasma', 'Serum', 'DNA', 'RNA'][i % 5]!, Status: 'Received', Freezer: 'A1', Collected: `2026-12-${10 + i}` },
}))
function seeded(seed: number) {
  return () => {
    seed = (seed + 0x6d2b79f5) | 0
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}
const table = (text: string) => text.split('\r\n').slice(3)
const separator = (text: string) => [',', ';', '\t', '|'].reduce((a, b) => (table(text)[0]!.split(a).length >= table(text)[0]!.split(b).length ? a : b))

test('1,000 startups: always varied, never the same', () => {
  const sets = Array.from({ length: 1000 }, (_, seed) => makeMessyFiles(rows, { random: seeded(seed), avoid: ['SpectraOne'] }))
  expect(new Set(sets.map((set) => set.map((f) => f.text).join())).size).toBe(1000)
  for (const set of sets) {
    const [first, next, other] = set as [typeof set[0], typeof set[0], typeof set[0]]
    expect(set).toHaveLength(3)
    // The first machine sends two different files with the same layout.
    expect(next!.machine).toBe(first!.machine)
    expect(table(next!.text)[0]).toBe(table(first!.text)[0])
    expect(next!.text).not.toBe(first!.text)
    // Everything the second file says was already in the first, so once taught there is nothing left to ask.
    expect(first!.truth.words).toMatchObject(next!.truth.words)
    // The other machine differs in every way that matters.
    expect(other!.machine).not.toBe(first!.machine)
    expect(other!.machine).not.toBe('SpectraOne')
    expect(separator(other!.text)).not.toBe(separator(first!.text))
    expect(Object.keys(other!.truth.words.Status!)).not.toEqual(Object.keys(first!.truth.words.Status!))
    // One of the two machines writes numbers like 1.5e-4.
    expect(/\de[+-]\d/.test(first!.text) !== /\de[+-]\d/.test(other!.text)).toBe(true)
    // Every file needs help and has something wrong in it.
    for (const file of set) expect(Object.keys(file!.truth.columns).length).toBeGreaterThanOrEqual(8)
    const ids = set.map((f) => new Set(f!.text.match(/S-\d+/g)))
    expect([...ids[0]!].some((id) => ids[1]!.has(id) || ids[2]!.has(id))).toBe(false)
  }
  if (process.env.WRITE_SETS) writeFileSync(process.env.WRITE_SETS, JSON.stringify(sets.slice(0, 200)))
})

test('works in a lab with hardly any samples', () => {
  expect(makeMessyFiles([], { random: seeded(1) })).toHaveLength(3)
})

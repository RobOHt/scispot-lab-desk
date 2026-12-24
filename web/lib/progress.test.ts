import { expect, test } from 'vitest'
import type { Import, Waiting } from './api'
import { progress } from './progress'

const item: Import = {
  id: 'f1', name: 'a.csv', status: 'read', suggested: 2,
  problems: [
    { line: 8, rowId: 'S-1', problem: '', options: [{ line: 8, fields: {}, bad: [] }, { line: 14, fields: {}, bad: [] }] },
    { line: 9, rowId: '', problem: 'too short' },
  ],
}
const waiting = (n: number, file = 'f1') => Array.from({ length: n }, (_, i) => ({ id: `${file}${i}`, source: `import:${file}` }) as Waiting)
const chosen = (line: number): Import => ({ ...item, problems: [{ ...item.problems![0]!, chosen: line }, item.problems![1]!] })

test('the card follows what is really left', () => {
  expect(progress(item, waiting(2)).text).toBe('2 suggestions from this file, listed below. One choice for you here.')
  expect(progress(item, []).text).toBe('One choice for you here.')
  expect(progress(chosen(14), waiting(1)).text).toBe('1 of 3 suggestions still to check, listed below.')
  expect(progress(chosen(14), [])).toEqual({ done: true, text: 'Finished. Nothing left to check from this file.' })
  expect(progress(chosen(0), []).done).toBe(true)
  // Another file's suggestions don't count.
  expect(progress(chosen(0), waiting(3, 'f2')).done).toBe(true)
  expect(progress({ ...item, suggested: 0, problems: [] }, []).text).toContain('no changes')
})

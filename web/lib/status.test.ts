import { expect, test } from 'vitest'
import type { Import, Waiting } from './api'
import { statusOf } from './status'

const line = (n: number) => ({ line: n, fields: { Name: 'a' }, bad: [] })
const item: Import = {
  id: 'f1', name: 'a.csv', status: 'read', suggested: 2, approved: 0, declined: 0,
  problems: [{ line: 8, rowId: 'S-1', problem: '', options: [line(8), line(14)] }, { line: 9, rowId: '', problem: 'too short' }],
}
const lab = (n: number, file = 'f1') => ({ waiting: Array.from({ length: n }, (_, i) => ({ id: `${file}${i}`, source: `import:${file}` }) as Waiting) })
const chosen = (n: number): Import => ({ ...item, problems: [{ ...item.problems![0]!, chosen: n }, item.problems![1]!] })
const says = (i: Import, n: number, file?: string) => { const s = statusOf(i, lab(n, file)); return `${s.kind} ${s.step} ${s.label}` }

test('a file always shows what is really left to do', () => {
  expect(says({ ...item, status: 'reading' }, 0)).toBe('busy 0 Reading…')
  expect(says({ ...item, status: 'questions' }, 0)).toBe('you 1 Needs your answers')
  expect(says(item, 2)).toBe('you 2 3 to check')
  expect(says(item, 0)).toBe('you 2 1 to check')
  expect(says(chosen(14), 1)).toBe('you 2 1 to check')
  expect(says(chosen(14), 0)).toBe('done 3 Finished')
  expect(says(chosen(0), 3, 'another file')).toBe('done 3 Finished')
  expect(says({ ...item, status: 'refused' }, 0)).toBe('bad 0 Couldn’t be read')
})

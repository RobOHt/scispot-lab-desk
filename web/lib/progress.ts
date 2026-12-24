import type { Import, Waiting } from './api'

const count = (n: number, one: string) => `${n} ${n === 1 ? one : `${one}s`}`

/** What is left to do for one file, worked out from the lab as it is now. */
export function progress(item: Import, waiting: Waiting[]): { done: boolean; text: string } {
  const problems = item.problems ?? []
  const choices = problems.filter((p) => p.options?.length && p.chosen === undefined).length
  const left = waiting.filter((change) => change.source === `import:${item.id}`).length
  // A line you chose became a suggestion too, unless the record already matched.
  const total = Math.max(left, (item.suggested ?? 0) + problems.filter((p) => p.chosen).length)
  const parts: string[] = []
  if (left > 0) parts.push(left === total ? `${count(left, 'suggestion')} from this file, listed below.` : `${left} of ${count(total, 'suggestion')} still to check, listed below.`)
  if (choices > 0) parts.push(`${choices === 1 ? 'One choice' : `${choices} choices`} for you here.`)
  if (parts.length > 0) return { done: false, text: parts.join(' ') }
  return { done: true, text: total > 0 ? 'Finished. Nothing left to check from this file.' : 'Finished. This file had no changes to suggest.' }
}

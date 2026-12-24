import type { Import, State, Waiting } from './api'

export const STEPS = ['Read', 'Explain', 'Check', 'Finished'] as const

export interface Status {
  /** busy: we are working. you: waiting for the person. */
  kind: 'busy' | 'you' | 'done' | 'bad'
  label: string
  step: 0 | 1 | 2 | 3
  waiting: Waiting[]
  choices: number
}

/** Where one file stands, worked out from the lab as it is now. */
export function statusOf(item: Import, state: Pick<State, 'waiting'>): Status {
  const waiting = state.waiting.filter((change) => change.source === `import:${item.id}`)
  const choices = (item.problems ?? []).filter((p) => p.options?.length && p.chosen === undefined).length
  const at = { waiting, choices }
  if (item.status === 'reading') return { ...at, kind: 'busy', label: 'Reading…', step: 0 }
  if (item.status === 'refused') return { ...at, kind: 'bad', label: 'Couldn’t be read', step: 0 }
  if (item.status === 'questions') return { ...at, kind: 'you', label: 'Needs your answers', step: 1 }
  const left = waiting.length + choices
  if (left > 0) return { ...at, kind: 'you', label: `${left} to check`, step: 2 }
  return { ...at, kind: 'done', label: 'Finished', step: 3 }
}

export const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`

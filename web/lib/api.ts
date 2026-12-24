export interface Row {
  rowId: string
  fields: Record<string, string>
  version: number
  changedBy: string
  changedAt: string
}
export interface Waiting {
  id: string
  rowId: string
  by: string
  source: string
  line: number
  isNew: boolean
  seen: number
  before: Record<string, string>
  after: Record<string, string>
}
export interface ColumnQuestion { header: string; examples: string[]; guess: string | null; why: string; unit: string | null }
export interface WordQuestion { column: string; word: string; guess: string | null }
export interface Problem {
  line: number
  rowId: string
  problem: string
  /** Lines the person can choose from. bad: values in that line we couldn't read. */
  options?: { line: number; fields: Record<string, string>; bad: string[] }[]
  /** The line they chose. 0 means they left it out. */
  chosen?: number
}
export interface Import {
  id: string
  name: string
  status: 'reading' | 'questions' | 'read' | 'refused'
  startedAt?: string
  machine?: string
  askColumns?: ColumnQuestion[]
  askWords?: WordQuestion[]
  ai?: 'used' | 'down' | 'limit'
  problem?: string
  problems?: Problem[]
  suggested?: number
  unchanged?: number
  learned?: number
  approved: number
  declined: number
}
export interface Machine { id: string; name: string; columns: Record<string, string>; units: Record<string, string>; words: Record<string, Record<string, string>> }
export interface State {
  name: string
  columns: string[]
  choices: Record<string, string[]>
  units: Record<string, string[]>
  rows: Row[]
  waiting: Waiting[]
  imports: Import[]
  machines: Machine[]
}

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message)
  }
}

async function call<T>(path: string, body?: unknown): Promise<T> {
  let response: Response
  try {
    response = await fetch(`/api${path}`, {
      ...(body === undefined ? {} : { method: 'POST', body: JSON.stringify(body) }),
      headers: { 'x-lab': '1', 'content-type': 'application/json' },
      signal: AbortSignal.timeout(28_000),
    })
  } catch {
    throw new ApiError(0, "Can't reach the lab right now. Check your internet and try again")
  }
  const answer = (await response.json().catch(() => null)) as (T & { error?: string }) | null
  if (!response.ok || answer === null) throw new ApiError(response.status, answer?.error ?? 'Something broke on our side. Please try again')
  return answer
}

export const api = {
  state: () => call<State>('/state'),
  start: (name: string) => call('/start', { name }),
  leave: () => call('/leave', {}),
  decide: (approve: boolean, items: { id: string; seen: number }[]) =>
    call<{ done: number; blocked: { id: string; error: string }[] }>('/changes', { approve, items }),
  answer: (id: string, columns: Record<string, string>, units: Record<string, string>, words: { column: string; word: string; choice: string | null }[]) =>
    call(`/files/${id}/answers`, { columns, units, words }),
  choose: (id: string, line: number, choose: number) => call<{ result: string }>(`/files/${id}/choose`, { line, choose }),
  dismiss: (id: string) => call(`/files/${id}/dismiss`, {}),
  forget: (id: string) => call(`/machines/${id}/forget`, {}),
  search: (words: string) => call<{ rowIds: string[] }>(`/search?q=${encodeURIComponent(words)}`),
  async upload(name: string, file: Blob) {
    const { id, form } = await call<{ id: string; form: { url: string; fields: Record<string, string> } }>('/files', { name })
    const body = new FormData()
    for (const [key, value] of Object.entries(form.fields)) body.append(key, value)
    body.append('file', file)
    const answer = await fetch(form.url, { method: 'POST', body }).catch(() => null)
    if (!answer?.ok) await call(`/files/${id}/dismiss`, {}).catch(() => null)
    if (!answer?.ok) throw new ApiError(answer?.status ?? 0, "The file didn't upload. Please try again")
    return id
  },
}

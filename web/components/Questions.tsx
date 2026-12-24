'use client'

import { useState, type FormEvent, type ReactNode } from 'react'
import { api, type Import, type State } from '@/lib/api'

const UNSET = '?'

/** Asked once per machine. The answers are saved, so its next file needs no help. */
export function Questions({ item, state, act, remove }: { item: Import; state: State; act: (job: () => Promise<string | void>) => Promise<void>; remove: ReactNode }) {
  const askColumns = item.askColumns ?? []
  const askWords = item.askWords ?? []
  const [columns, setColumns] = useState(() => Object.fromEntries(askColumns.map((q) => [q.header, q.guess ?? UNSET])))
  const [units, setUnits] = useState<Record<string, string>>({})
  const [words, setWords] = useState(() => Object.fromEntries(askWords.map((q) => [`${q.column}|${q.word}`, q.guess ?? UNSET])))
  const [tried, setTried] = useState(false)
  const [busy, setBusy] = useState(false)

  // If you change what a column means, the questions about its words no longer apply.
  const shown = askWords.filter((q) => {
    const from = askColumns.find((c) => c.guess === q.column)
    return !from || columns[from.header] === q.column
  })
  const groups = [...new Set(shown.map((q) => q.column))]
  // A number without a unit is useless, and we never assume one.
  const needsUnit = askColumns.filter((q) => q.unit === null && columns[q.header]! in state.units)
  const unitMissing = (header: string) => needsUnit.some((q) => q.header === header) && !state.units[columns[header]!]!.includes(units[header] ?? '')
  const fits = (unit: string | null, column: string) => unit === null || !(column in state.units) || state.units[column]!.includes(unit)
  const missing = askColumns.filter((q) => unitMissing(q.header)).length + Object.values(columns).filter((v) => v === UNSET).length + shown.filter((q) => words[`${q.column}|${q.word}`] === UNSET).length
  const guessed = askColumns.some((q) => q.guess !== null) || askWords.some((q) => q.guess !== null)

  const save = async (event: FormEvent) => {
    event.preventDefault()
    setTried(true)
    if (missing > 0) return
    setBusy(true)
    await act(async () => {
      await api.answer(item.id, columns, Object.fromEntries(needsUnit.map((q) => [q.header, units[q.header]!])), shown.map((q) => ({ column: q.column, word: q.word, choice: words[`${q.column}|${q.word}`]! })))
    })
    setBusy(false)
  }

  return (
    <form className="card ask" onSubmit={(event) => void save(event)}>
      <div className="bar"><h2>What does {item.machine || item.name} mean?</h2>{remove}</div>
      <p>
        {guessed ? 'The AI filled in its best guesses. Check them, and change what’s wrong.' : item.ai === 'limit' ? 'The AI has reached its limit for today, so please fill these in yourself.' : 'The AI couldn’t help this time, so please fill these in yourself.'}{' '}
        You only do this once for this machine.
      </p>
      <div className="quiz">
        {askColumns.length > 0 && <h3>Its columns</h3>}
        {askColumns.map((q, i) => (
          <div className={tried && (columns[q.header] === UNSET || unitMissing(q.header)) ? 'row missing' : 'row'} key={q.header}>
            <label className="theirs" htmlFor={`${item.id}-c${i}`}>
              <b>{q.header}</b> <span className="soft small">{q.examples.length > 0 ? `such as ${q.examples.slice(0, 2).join(' or ')}` : 'always empty'}{q.unit === '?' && '. We can’t convert its unit, so it can only be left out'}</span>
            </label>
            <select id={`${item.id}-c${i}`} value={columns[q.header]} onChange={(event) => setColumns({ ...columns, [q.header]: event.target.value })}>
              <option value={UNSET} disabled>Choose…</option>
              {state.columns.map((name) => <option key={name} disabled={!fits(q.unit, name)}>{name}</option>)}
              <option value="">Leave it out</option>
            </select>
            {needsUnit.includes(q) && (
              <>
                <label className="unit" htmlFor={`${item.id}-u${i}`}>The file doesn&rsquo;t say the unit. What is it?</label>
                <select id={`${item.id}-u${i}`} value={unitMissing(q.header) ? '' : units[q.header]} onChange={(event) => setUnits({ ...units, [q.header]: event.target.value })}>
                  <option value="" disabled>Choose the unit…</option>
                  {state.units[columns[q.header]!]!.map((unit) => <option key={unit} value={unit}>{unit.replace(/^u/, 'µ').replace(/l$/, 'L').replace('/ul', '/µL')}</option>)}
                </select>
              </>
            )}
          </div>
        ))}
        {groups.map((column) => [
          <h3 key={column}>Its words for {column}</h3>,
          ...shown.filter((q) => q.column === column).map((q) => {
            const key = `${q.column}|${q.word}`
            return (
              <div className={tried && words[key] === UNSET ? 'row missing' : 'row'} key={key}>
                <label className="theirs" htmlFor={`${item.id}-${key}`}><b>{q.word}</b></label>
                <select id={`${item.id}-${key}`} value={words[key]} onChange={(event) => setWords({ ...words, [key]: event.target.value })}>
                  <option value={UNSET} disabled>Choose…</option>
                  {state.choices[column]!.map((name) => <option key={name}>{name}</option>)}
                  <option value="">Not clear, leave those lines out</option>
                </select>
              </div>
            )
          }),
        ])}
        {tried && missing > 0 && <p className="problem" role="alert">{missing === 1 ? 'One answer is' : `${missing} answers are`} still missing.</p>}
        <div><button className="main" disabled={busy}>{busy ? 'Saving…' : 'Looks right, read the file'}</button></div>
      </div>
    </form>
  )
}

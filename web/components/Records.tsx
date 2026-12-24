'use client'

import { useEffect, useState } from 'react'
import { api, type State } from '@/lib/api'
import type { Act } from './Lab'

export function Samples({ state }: { state: State }) {
  const [words, setWords] = useState('')
  const [found, setFound] = useState<{ words: string; ids: ReadonlySet<string> } | null>(null)
  const [problem, setProblem] = useState('')
  const [all, setAll] = useState(false)
  const wanted = words.trim()
  useEffect(() => {
    setProblem('')
    if (!wanted) return setFound(null)
    let stale = false
    const timer = setTimeout(() => {
      api.search(wanted).then(
        ({ rowIds }) => !stale && setFound({ words: wanted, ids: new Set(rowIds) }),
        (error: Error) => !stale && setProblem(error.message),
      )
    }, 250)
    return () => {
      stale = true
      clearTimeout(timer)
    }
  }, [wanted, state.rows])
  // Until the answer for these exact words is here, don't show other rows as if they were the results.
  const searching = wanted !== '' && found?.words !== wanted && !problem
  const rows = wanted && found ? state.rows.filter((row) => found.ids.has(row.rowId)) : state.rows
  const fields = state.columns.slice(1)
  return (
    <section aria-labelledby="samples">
      <h1 id="samples">Samples</h1>
      <p className="soft lead">Your records. A green row was changed by an approval in this lab.</p>
      <input type="search" placeholder="Search, for example: rejected plasma" aria-label="Search samples" value={words} onChange={(event) => setWords(event.target.value)} />
      {problem && <p className="problem">{problem}</p>}
      {searching && <p className="soft" role="status" style={{ marginTop: 12 }}>Searching…</p>}
      <div className="scroll" style={{ opacity: searching ? 0.35 : 1 }} tabIndex={0} role="region" aria-label="Table of samples">
        <table>
          <thead><tr>{state.columns.map((name) => <th key={name}>{name}</th>)}<th>Last approved by</th></tr></thead>
          <tbody>
            {(all ? rows : rows.slice(0, 200)).map((row) => (
              <tr key={row.rowId} className={row.changedBy === 'Practice data' ? '' : 'fresh'}>
                <td><b>{row.rowId}</b></td>
                {fields.map((name) => <td key={name} className={/mL/.test(name) ? 'number' : ''}>{row.fields[name]}</td>)}
                <td className="soft">{row.changedBy === 'Practice data' ? row.changedBy : `${row.changedBy}, ${new Date(row.changedAt).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!all && rows.length > 200 && <p style={{ marginTop: 12 }}>Showing 200 of {rows.length} samples. <button className="link" onClick={() => setAll(true)}>Show all</button></p>}
      {rows.length === 0 && !searching && <p className="soft" style={{ marginTop: 12 }}>No samples match &ldquo;{wanted}&rdquo;. A sample you just approved can take a few seconds to show up in search.</p>}
    </section>
  )
}

export function Machines({ state, act }: { state: State; act: Act }) {
  return (
    <section aria-labelledby="machines">
      <h1 id="machines">Machines it knows</h1>
      <p className="soft lead">{state.machines.length > 0 ? 'What you taught it about each machine. Forget one, and it will ask again.' : 'Nothing yet. When you explain a machine’s file, what you said is kept here.'}</p>
      {state.machines.map((machine) => (
        <div className="card" key={machine.id}>
          <div className="bar">
            <b>{machine.name}</b>
            <button onClick={() => void act(async () => { await api.forget(machine.id) })} aria-label={`Forget ${machine.name}`}>Forget</button>
          </div>
          <details>
            <summary>What it learned</summary>
            <ul>
              {Object.entries(machine.columns).map(([theirs, ours]) => <li key={theirs}>&ldquo;{theirs}&rdquo; {ours ? <>means <b>{ours}</b>{machine.units[theirs] && ` in ${machine.units[theirs]}`}</> : 'is left out'}</li>)}
              {Object.entries(machine.words).flatMap(([column, words]) =>
                Object.entries(words).map(([theirs, ours]) => <li key={`${column}-${theirs}`}>{column} &ldquo;{theirs}&rdquo; {ours ? <>means <b>{ours}</b></> : 'is unclear, so that line is left out'}</li>),
              )}
            </ul>
          </details>
        </div>
      ))}
    </section>
  )
}

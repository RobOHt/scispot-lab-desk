'use client'

import { useState } from 'react'
import { api, type Import, type Problem, type State, type Waiting } from '@/lib/api'
import { count, statusOf, STEPS } from '@/lib/status'
import type { Act } from './Lab'
import { Questions } from './Questions'

/** One file, and only what it needs from you right now. */
export function FileView({ item, state, act }: { item: Import; state: State; act: Act }) {
  const status = statusOf(item, state)
  const removable = status.waiting.length === 0
  const remove = () => act(async () => {
    await api.dismiss(item.id)
    location.hash = 'add'
  })
  const asked = (item.askColumns?.length ?? 0) + (item.askWords?.length ?? 0) > 0
  const notes = item.problems?.filter((p) => !p.options?.length || p.chosen !== undefined) ?? []
  return (
    <section aria-labelledby="file">
      <div className="bar">
        <h1 id="file">{item.machine || item.name}</h1>
        {removable && <button className="link small" onClick={() => void remove()}>Remove from list</button>}
      </div>
      <p className="soft small filename">{item.machine ? item.name : 'The file doesn’t name its machine'}</p>
      {status.kind !== 'bad' && (
        <ol className="steps" aria-label="Progress">
          {STEPS.map((name, i) => (
            <li key={name} className={i < status.step || status.step === 3 ? 'past' : i === status.step ? 'now' : ''} aria-current={i === status.step ? 'step' : undefined}>{name}</li>
          ))}
        </ol>
      )}

      {status.kind === 'busy' && <p className="calm">Reading the file. If it uses names we don&rsquo;t know, the AI looks at them too, which can take up to 15 seconds.</p>}
      {status.kind === 'bad' && <div className="calm"><p className="problem"><b>This file couldn&rsquo;t be read</b></p><p>{item.problem}</p></div>}
      {item.status === 'questions' && <Questions item={item} state={state} act={act} />}
      {item.status === 'read' && (
        <>
          {!asked && (item.learned ?? 0) > 0 && <p className="calm good"><b>No questions this time.</b> It remembered what you said about this machine, so the AI wasn&rsquo;t needed.</p>}
          {status.kind === 'done' && <Finished item={item} />}
          {item.problems?.filter((p) => p.options?.length && p.chosen === undefined).map((p) => <Choice key={p.line} item={item} problem={p} columns={state.columns} act={act} />)}
          {status.waiting.length > 0 && <Changes waiting={status.waiting} columns={state.columns} act={act} />}
          {notes.length > 0 && (
            <details className="notes" open={notes.some((p) => !p.options?.length) && status.kind !== 'done'}>
              <summary>{count(notes.length, 'note')} about this file</summary>
              <ul>
                {notes.map((p) =>
                  p.options?.length
                    ? <li key={p.line}><b>{p.rowId}</b>: {p.chosen ? (p.options.length > 1 ? `you chose line ${p.chosen}.` : 'you kept the rest of the line.') : 'you left it out.'}</li>
                    : <li key={p.line}><b>Line {p.line}{p.rowId && ` (${p.rowId})`}</b> was left out. {p.problem}</li>,
                )}
              </ul>
            </details>
          )}
        </>
      )}
    </section>
  )
}

function Finished({ item }: { item: Import }) {
  const parts = [item.approved > 0 && `${item.approved} approved`, item.declined > 0 && `${item.declined} declined`, (item.unchanged ?? 0) > 0 && `${item.unchanged} already matched your records`].filter(Boolean)
  return (
    <div className="calm">
      <h2>All done with this file</h2>
      <p>{parts.length > 0 ? `${parts.join(', ')}.` : 'It had no changes to suggest.'}</p>
      <div className="buttons">
        <a className="button main" href="#samples">See the samples</a>
        <a className="button" href="#add">Add another file</a>
      </div>
    </div>
  )
}

/** Something only a person can settle, such as one sample with two different results. */
function Choice({ item, problem, columns, act }: { item: Import; problem: Problem; columns: string[]; act: Act }) {
  const [busy, setBusy] = useState(false)
  const options = problem.options ?? []
  const twice = options.length > 1
  const names = columns.filter((name) => options.some((o) => name in o.fields))
  const differs = names.filter((name) => new Set(options.map((o) => o.fields[name] ?? '')).size > 1)
  const same = names.filter((name) => !differs.includes(name))
  const choose = async (line: number) => {
    setBusy(true)
    await act(async () => {
      const { result } = await api.choose(item.id, problem.line, line)
      if (result === 'unchanged') return `${problem.rowId} already has those values, so there is nothing to approve.`
    })
    setBusy(false)
  }
  const list = (o: (typeof options)[number], which: string[]) => which.map((name) => `${name}: ${o.fields[name] ?? 'empty'}`).join(', ')
  return (
    <div className="choice" role="group" aria-label={`Choose for ${problem.rowId}`}>
      {twice ? (
        <p><b>{problem.rowId}</b> is in this file {options.length} times, with different results. Which line is right?</p>
      ) : (
        <p><b>{problem.rowId}</b>, line {problem.line}: {problem.problem}. Keep the rest of the line?</p>
      )}
      <div className="options">
        {options.map((o) => (
          <button key={o.line} disabled={busy} onClick={() => void choose(o.line)}>
            <b>{twice ? `Line ${o.line}` : 'Keep the rest'}</b>
            <span>{list(o, twice && differs.length > 0 ? differs : names)}</span>
            {twice && o.bad.map((text) => <span key={text} className="problem">Can&rsquo;t read {text}</span>)}
          </button>
        ))}
        <button disabled={busy} onClick={() => void choose(0)}><b>Leave it out</b><span>{twice ? 'Save neither' : 'Save nothing from this line'}</span></button>
      </div>
      {twice && same.length > 0 && <p className="soft small">The same in both: {list(options[0]!, same)}</p>}
    </div>
  )
}

function Changes({ waiting, columns, act }: { waiting: Waiting[]; columns: string[]; act: Act }) {
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set())
  const ordered = (fields: Record<string, string>) => columns.flatMap((name) => (name in fields ? [[name, fields[name]!] as const] : []))
  const decide = async (approve: boolean, list: Waiting[]) => {
    setBusy(new Set(list.map((c) => c.id)))
    await act(async () => {
      let blocked = 0
      for (let i = 0; i < list.length; i += 100) {
        const answer = await api.decide(approve, list.slice(i, i + 100).map(({ id, seen }) => ({ id, seen })))
        blocked += answer.blocked.length
        if (answer.blocked.length === 1 && list.length === 1) return answer.blocked[0]!.error
      }
      if (blocked > 0) return `${count(blocked, 'change')} not saved, because the record changed in the meantime. Please check again.`
    })
    setBusy(new Set())
  }
  return (
    <div className="changes">
      <div className="bar">
        <h2>{count(waiting.length, 'change')} to check</h2>
        {waiting.length > 1 && (
          <div className="buttons">
            <button disabled={busy.size > 0} onClick={() => void decide(false, waiting)}>Decline all</button>
            <button className="main" disabled={busy.size > 0} onClick={() => void decide(true, waiting)}>{busy.size > 1 ? 'Saving…' : 'Approve all'}</button>
          </div>
        )}
      </div>
      {waiting.map((change) => (
        <div className="change" key={change.id}>
          <div>
            <b>{change.rowId}</b> <span className="soft small">{change.isNew ? 'New sample, ' : ''}line {change.line}</span>
            {change.isNew ? (
              <p>{ordered(change.after).map(([name, value]) => `${name}: ${value}`).join(', ')}</p>
            ) : (
              ordered(change.after).map(([name, value]) => (
                <p key={name}>{name}: {change.before[name] ? <><del>{change.before[name]}</del> →{' '}</> : <span className="soft">empty → </span>}<b>{value}</b></p>
              ))
            )}
          </div>
          <div className="buttons">
            <button disabled={busy.size > 0} onClick={() => void decide(false, [change])} aria-label={`Decline the change to ${change.rowId}`}>Decline</button>
            <button className="main" disabled={busy.size > 0} onClick={() => void decide(true, [change])} aria-label={`Approve the change to ${change.rowId}`}>Approve</button>
          </div>
        </div>
      ))}
    </div>
  )
}

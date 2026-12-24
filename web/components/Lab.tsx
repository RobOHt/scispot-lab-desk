'use client'

import { useCallback, useEffect, useRef, useState, type DragEvent, type FormEvent } from 'react'
import { api, ApiError, type Import, type Problem, type State, type Waiting } from '@/lib/api'
import { makeMessyFiles, type MessyFile } from '@/lib/messy'
import { progress } from '@/lib/progress'
import { Preview } from './Preview'
import { Questions } from './Questions'

const DRAG = 'text/x-lab-file'
const LAST = 'lab-last-machines'

function newFiles(state: State): MessyFile[] {
  let avoid: string[] = []
  try {
    avoid = JSON.parse(localStorage.getItem(LAST) ?? '[]') as string[]
  } catch {
    // Private windows can refuse storage. Then the machines may repeat, but the files still differ.
  }
  const files = makeMessyFiles(state.rows, { avoid })
  try {
    localStorage.setItem(LAST, JSON.stringify([...new Set(files.map((file) => file.machine))]))
  } catch {
    // Same as above.
  }
  return files
}

export function Lab() {
  const [state, setState] = useState<State | 'loading' | 'out'>('loading')
  const [message, setMessage] = useState('')
  const [files, setFiles] = useState<MessyFile[]>([])
  const [used, setUsed] = useState<ReadonlySet<string>>(new Set())
  const [preview, setPreview] = useState<MessyFile | null>(null)
  const asked = useRef(0)
  const shown = useRef(0)

  const refresh = useCallback(async () => {
    const mine = ++asked.current
    try {
      const next = await api.state()
      if (mine < shown.current) return // a newer answer is already on screen
      shown.current = mine
      setState(next)
      setFiles((now) => (now.length > 0 ? now : newFiles(next)))
    } catch (error) {
      if (mine < shown.current) return
      if (error instanceof ApiError && error.status === 401) setState('out')
      else setMessage((error as Error).message)
    }
  }, [])

  const reading = typeof state === 'object' && state.imports.some((item) => item.status === 'reading')
  useEffect(() => {
    let stopped = false
    let timer: ReturnType<typeof setTimeout>
    // The next look starts only after the last one is done, so a slow connection still gets there.
    const loop = async () => {
      if (document.visibilityState === 'visible') await refresh()
      if (!stopped) timer = setTimeout(() => void loop(), reading ? 1200 : 10_000)
    }
    const again = () => document.visibilityState === 'visible' && void refresh()
    void loop()
    document.addEventListener('visibilitychange', again)
    return () => {
      stopped = true
      clearTimeout(timer)
      document.removeEventListener('visibilitychange', again)
    }
  }, [refresh, reading])

  /** Runs one action, then shows the lab as it is now. */
  const act = useCallback(
    async (job: () => Promise<string | void>) => {
      setMessage('')
      try {
        const said = await job()
        if (said) setMessage(said)
      } catch (error) {
        setMessage((error as Error).message)
      }
      await refresh()
    },
    [refresh],
  )

  const upload = (list: { name: string; data: Blob }[]) =>
    act(async () => {
      for (const file of list) {
        if (file.data.size > 1_000_000) throw new Error(`${file.name} is larger than 1 MB`)
        if (file.data.size === 0) throw new Error(`${file.name} is empty`)
        await api.upload(file.name, file.data)
        await refresh()
      }
    })
  const useSample = (id: string) => {
    const file = files.find((f) => f.id === id)
    if (!file) return
    setUsed((now) => new Set(now).add(id))
    void upload([{ name: file.name, data: new Blob([file.text], { type: 'text/csv' }) }])
  }

  if (state === 'loading') return <main aria-busy="true">{message ? <Message text={message} close={() => setMessage('')} /> : <p className="soft">Opening the lab…</p>}</main>
  if (state === 'out') return <Start done={() => { setFiles([]); setUsed(new Set()); void refresh() }} />
  return (
    <main>
      {message && <Message text={message} close={() => setMessage('')} />}
      <header className="bar">
        <h1>Lab Desk</h1>
        <span className="soft small">
          {state.name}{' '}
          <button className="link small" onClick={() => void act(async () => { await api.leave() })}>Leave</button>
        </span>
      </header>

      <DropZone upload={upload} useSample={useSample} />
      <div aria-live="polite">
        {state.imports.map((item) => <ImportCard key={`${item.id}-${item.status}-${item.askWords?.length ?? 0}`} item={item} state={state} act={act} />)}
      </div>
      <section aria-labelledby="try" style={{ marginTop: 24 }}>
        <div className="bar">
          <h2 id="try">Messy files to try</h2>
          <button className="link" onClick={() => { setFiles(newFiles(state)); setUsed(new Set()) }}>Make new ones</button>
        </div>
        <p className="soft small">Drag one into the box above, or press Use it. They&rsquo;re made up, and different every time.</p>
        <div className="files">
          {files.map((file) => (
            <div key={file.id} className={used.has(file.id) ? 'file used' : 'file'} draggable onDragStart={(event) => { event.dataTransfer.setData(DRAG, file.id); event.dataTransfer.effectAllowed = 'copy' }}>
              <b>{file.machine}</b>
              <span className="soft small">{file.note}</span>
              <pre aria-hidden="true">{file.text.split('\r\n').slice(3, 7).join('\n')}</pre>
              <div className="buttons">
                <button onClick={() => setPreview(file)} aria-label={`Preview the file from ${file.machine}, ${file.note}`}>Preview</button>
                <button onClick={() => useSample(file.id)} disabled={used.has(file.id)} aria-label={`Use the file from ${file.machine}, ${file.note}`}>{used.has(file.id) ? 'Used' : 'Use it'}</button>
              </div>
            </div>
          ))}
        </div>
      </section>

      {preview && <Preview file={preview} used={used.has(preview.id)} use={() => useSample(preview.id)} close={() => setPreview(null)} />}
      <Changes state={state} act={act} />
      <Samples state={state} />
      <Machines state={state} act={act} />
      <footer className="soft small">
        This is a practice lab with made-up samples. Only you can see it, and it&rsquo;s deleted after about a week. It isn&rsquo;t connected to Scispot.
        For words it doesn&rsquo;t know, a few examples from your file go to an AI model (Claude), so please don&rsquo;t upload real patient data.
      </footer>
    </main>
  )
}

type Act = (job: () => Promise<string | void>) => Promise<void>

function Message({ text, close }: { text: string; close: () => void }) {
  return (
    <div className="message" role="alert">
      <span>{text}</span>
      <button onClick={close}>Close</button>
    </div>
  )
}

function Start({ done }: { done: () => void }) {
  const [name, setName] = useState('')
  const [problem, setProblem] = useState('')
  const [busy, setBusy] = useState(false)
  const go = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    try {
      await api.start(name)
      done()
    } catch (error) {
      setProblem((error as Error).message)
      setBusy(false)
    }
  }
  return (
    <main className="start">
      <h1>Get messy lab files into clean records</h1>
      <p>Drop in a file from a lab machine. Check what it would change. Nothing is saved until you approve it.</p>
      <form onSubmit={(event) => void go(event)}>
        <label htmlFor="name">Your name, for the &ldquo;approved by&rdquo; column</label>
        <input id="name" type="text" value={name} onChange={(event) => setName(event.target.value)} maxLength={40} required autoComplete="given-name" />
        <button className="main" disabled={busy}>{busy ? 'Setting up your lab…' : 'Open a practice lab'}</button>
        {problem && <p className="problem" role="alert">{problem}</p>}
      </form>
    </main>
  )
}

function DropZone({ upload, useSample }: { upload: (files: { name: string; data: Blob }[]) => Promise<void>; useSample: (id: string) => void }) {
  const [over, setOver] = useState(false)
  // A file dropped next to the box would otherwise open in the browser and close the lab.
  useEffect(() => {
    const stop = (event: Event) => event.preventDefault()
    window.addEventListener('dragover', stop)
    window.addEventListener('drop', stop)
    return () => {
      window.removeEventListener('dragover', stop)
      window.removeEventListener('drop', stop)
    }
  }, [])
  const send = (list: FileList | null) => {
    if (list?.length) void upload([...list].map((file) => ({ name: file.name, data: file })))
  }
  const drop = (event: DragEvent) => {
    event.preventDefault()
    setOver(false)
    const sample = event.dataTransfer.getData(DRAG)
    if (sample) useSample(sample)
    else send(event.dataTransfer.files)
  }
  return (
    <section style={{ marginTop: 20 }}>
      <label className={over ? 'drop over' : 'drop'} onDragOver={(event) => { event.preventDefault(); event.dataTransfer.dropEffect = 'copy'; setOver(true) }} onDragLeave={() => setOver(false)} onDrop={drop}>
        <b>Drop a results file here</b>
        <span className="soft">or click to choose one (CSV or text)</span>
        <input className="hidden" type="file" accept=".csv,.txt,.tsv,text/csv,text/plain" multiple onChange={(event) => { send(event.target.files); event.target.value = '' }} />
      </label>
    </section>
  )
}

const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`

function ImportCard({ item, state, act }: { item: Import; state: State; act: Act }) {
  const who = item.machine || item.name
  const remove = <button className="link small" onClick={() => void act(async () => { await api.dismiss(item.id) })} aria-label={`Hide ${item.name}`}>Hide</button>
  if (item.status === 'reading') {
    return <div className="card"><div className="bar"><b>{item.name}</b>{remove}</div><p className="soft">Reading it. If it uses names we don&rsquo;t know, the AI looks at them too, which takes a few seconds.</p></div>
  }
  if (item.status === 'questions') return <Questions item={item} state={state} act={act} remove={remove} />
  if (item.status === 'refused') {
    return <div className="card"><div className="bar"><b>{item.name}</b>{remove}</div><p className="problem">{item.problem}</p></div>
  }
  const open = item.problems?.filter((p) => p.options?.length && p.chosen === undefined) ?? []
  const settled = item.problems?.filter((p) => !open.includes(p)) ?? []
  const { done, text } = progress(item, state.waiting)
  const asked = (item.askColumns?.length ?? 0) + (item.askWords?.length ?? 0) > 0
  const list = (
    <ul>
      {settled.map((p) =>
        p.options?.length
          ? <li key={p.line}><b>{p.rowId}</b>: {p.chosen ? (p.options.length > 1 ? `you chose line ${p.chosen}.` : 'you kept the rest of the line.') : 'you left it out.'}</li>
          : <li key={p.line}>Line {p.line}{p.rowId && ` (${p.rowId})`} was left out. {p.problem}</li>,
      )}
    </ul>
  )
  if (done) {
    return (
      <div className="card done">
        <div className="bar"><span><b>{who}</b> <span className="soft">{text}</span></span>{remove}</div>
        {settled.length > 0 && <details className="small"><summary>Notes on {count(settled.length, 'line')}</summary>{list}</details>}
      </div>
    )
  }
  return (
    <div className="card">
      <div className="bar"><b>{who}</b>{remove}</div>
      {!asked && (item.learned ?? 0) > 0 && <p><b>No questions this time.</b> It remembered what you said about this machine, so the AI wasn&rsquo;t needed.</p>}
      <p>
        {text}
        {(item.unchanged ?? 0) > 0 && ` ${count(item.unchanged!, 'line')} already matched your records.`}
      </p>
      {open.map((p) => <Choice key={p.line} item={item} problem={p} columns={state.columns} act={act} />)}
      {settled.length > 0 && list}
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

function Changes({ state, act }: { state: State; act: Act }) {
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set())
  const { waiting } = state
  const ordered = (fields: Record<string, string>) => state.columns.flatMap((name) => (name in fields ? [[name, fields[name]!] as const] : []))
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
  // Two files can suggest something for the same sample. The first is saved, then the next is shown against the new record.
  const firsts = waiting.filter((c, i) => waiting.findIndex((other) => other.rowId === c.rowId) === i)
  return (
    <section aria-labelledby="waiting">
      <div className="bar" style={{ marginBottom: 12 }}>
        <h2 id="waiting">{waiting.length > 0 ? `Waiting for your approval (${waiting.length})` : 'Nothing is waiting for approval'}</h2>
        {waiting.length > 1 && <button className="main" disabled={busy.size > 0} onClick={() => void decide(true, firsts)}>{busy.size > 1 ? 'Saving…' : `Approve ${firsts.length === waiting.length ? 'all' : firsts.length}`}</button>}
      </div>
      {waiting.length === 0 && <p className="soft">Drop in a file and its changes will show up here.</p>}
      {waiting.map((change) => (
        <div className="change" key={change.id}>
          <div>
            <b>{change.rowId}</b> <span className="soft small">{change.isNew ? 'New sample, ' : ''}from {change.by}, line {change.line}</span>
            {change.isNew ? (
              <p>{ordered(change.after).filter(([, value]) => value).map(([name, value]) => `${name}: ${value}`).join(', ')}</p>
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
    </section>
  )
}

function Samples({ state }: { state: State }) {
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
  const rows = wanted && found ? state.rows.filter((row) => found.ids.has(row.rowId)) : state.rows
  const fields = state.columns.slice(1)
  return (
    <section aria-labelledby="samples">
      <h2 id="samples" style={{ marginBottom: 12 }}>Samples</h2>
      <input type="search" placeholder="Search, for example: rejected plasma" aria-label="Search samples" value={words} onChange={(event) => setWords(event.target.value)} />
      {problem && <p className="problem">{problem}</p>}
      <div className="scroll" tabIndex={0} role="region" aria-label="Table of samples">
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
      {rows.length === 0 && <p className="soft" style={{ marginTop: 12 }}>No samples match &ldquo;{wanted}&rdquo;. A sample you just approved can take a few seconds to show up in search.</p>}
    </section>
  )
}

function Machines({ state, act }: { state: State; act: Act }) {
  if (state.machines.length === 0) return null
  return (
    <section aria-labelledby="machines">
      <h2 id="machines">Machines it has learned</h2>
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

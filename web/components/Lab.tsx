'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError, type State } from '@/lib/api'
import { makeMessyFiles, type MessyFile } from '@/lib/messy'
import { AddFile, type Upload } from './AddFile'
import { FileView } from './FileView'
import { Machines, Samples } from './Records'
import { Sidebar } from './Sidebar'
import { Start } from './Start'

const LAST = 'lab-last-machines'
/** Runs one action, shows what it says, then shows the lab as it is now. */
export type Act = (job: () => Promise<string | void>) => Promise<void>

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

/** The part after # says what the main area shows, so Back and refresh work. */
function useView(): string {
  const [view, setView] = useState('add')
  useEffect(() => {
    const read = () => {
      setView(location.hash.slice(1) || 'add')
      window.scrollTo(0, 0)
    }
    read()
    window.addEventListener('hashchange', read)
    return () => window.removeEventListener('hashchange', read)
  }, [])
  return view
}

export function Lab() {
  const [state, setState] = useState<State | 'loading' | 'out'>('loading')
  const [message, setMessage] = useState('')
  const [files, setFiles] = useState<MessyFile[]>([])
  const [used, setUsed] = useState<ReadonlySet<string>>(new Set())
  const view = useView()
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

  const act: Act = useCallback(
    async (job) => {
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

  const upload: Upload = (list) =>
    act(async () => {
      let first = true
      for (const file of list) {
        if (file.data.size > 1_000_000) throw new Error(`${file.name} is larger than 1 MB`)
        if (file.data.size === 0) throw new Error(`${file.name} is empty`)
        const id = await api.upload(file.name, file.data)
        await refresh()
        if (first) location.hash = `file-${id}`
        first = false
      }
    })
  const useSample = (id: string) => {
    const file = files.find((f) => f.id === id)
    if (!file || used.has(id)) return
    setUsed((now) => new Set(now).add(id))
    void upload([{ name: file.name, data: new Blob([file.text], { type: 'text/csv' }) }])
  }
  const reset = () => {
    setFiles([])
    setUsed(new Set())
    location.hash = 'add'
    void refresh()
  }

  const alert = message && <Message text={message} close={() => setMessage('')} />
  if (state === 'loading') return <main className="start" aria-busy="true">{alert || <p className="soft">Opening the lab…</p>}</main>
  if (state === 'out') return <Start done={reset} />
  const item = state.imports.find((i) => view === `file-${i.id}`)
  return (
    <div className="shell">
      <Sidebar state={state} view={view} leave={() => void act(async () => { await api.leave() })} />
      <main>
        {alert}
        {item ? <FileView key={item.id} item={item} state={state} act={act} />
          : view === 'samples' ? <Samples state={state} />
          : view === 'machines' ? <Machines state={state} act={act} />
          : <AddFile files={files} used={used} upload={upload} useSample={useSample} renew={() => { setFiles(newFiles(state)); setUsed(new Set()) }} />}
        <footer className="soft small">
          A practice lab with made-up samples. Only you can see it, and it&rsquo;s deleted after about a week. Not connected to Scispot.
          For words it doesn&rsquo;t know, a few examples from your file go to an AI model (Claude), so please don&rsquo;t upload real patient data.
        </footer>
      </main>
    </div>
  )
}

function Message({ text, close }: { text: string; close: () => void }) {
  return (
    <div className="message" role="alert">
      <span>{text}</span>
      <button onClick={close}>Close</button>
    </div>
  )
}

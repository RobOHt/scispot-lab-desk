'use client'

import { useState, type FormEvent } from 'react'
import { api } from '@/lib/api'

export function Start({ done }: { done: () => void }) {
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

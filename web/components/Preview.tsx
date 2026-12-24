'use client'

import { useEffect, useRef } from 'react'
import type { MessyFile } from '@/lib/messy'

/** The whole file, exactly as the machine wrote it. The line numbers match the ones in our messages. */
export function Preview({ file, used, use, close }: { file: MessyFile; used: boolean; use: () => void; close: () => void }) {
  const box = useRef<HTMLDialogElement>(null)
  useEffect(() => box.current?.showModal(), [])
  const lines = file.text.replace(/\r\n$/, '').split('\r\n')
  return (
    <dialog ref={box} className="preview" onClose={close} onClick={(event) => event.target === box.current && box.current.close()} aria-labelledby="preview-title">
      <div className="inside">
        <h2 id="preview-title">{file.name}</h2>
        <p className="soft small">Exactly as the machine wrote it. Scroll sideways to see it all.</p>
        <div className="raw" tabIndex={0} role="region" aria-label="File contents">
          <ol>{lines.map((line, i) => <li key={i}>{line || ' '}</li>)}</ol>
        </div>
        <div className="bar">
          <button onClick={() => box.current?.close()}>Close</button>
          <button className="main" disabled={used} onClick={() => { use(); box.current?.close() }}>{used ? 'Used' : 'Use this file'}</button>
        </div>
      </div>
    </dialog>
  )
}

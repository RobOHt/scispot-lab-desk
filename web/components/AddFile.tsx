'use client'

import { useEffect, useState, type DragEvent } from 'react'
import type { MessyFile } from '@/lib/messy'
import { Preview } from './Preview'

const DRAG = 'text/x-lab-file'
export type Upload = (files: { name: string; data: Blob }[]) => Promise<void>

/** The first screen: bring a file in. */
export function AddFile({ files, used, upload, useSample, renew }: { files: MessyFile[]; used: ReadonlySet<string>; upload: Upload; useSample: (id: string) => void; renew: () => void }) {
  const [preview, setPreview] = useState<MessyFile | null>(null)
  return (
    <section aria-labelledby="add">
      <h1 id="add">Add a file</h1>
      <p className="soft lead">Drop in what a lab machine gave you. You check every change before it&rsquo;s saved.</p>
      <DropZone upload={upload} useSample={useSample} />
      <div className="bar" style={{ marginTop: 32 }}>
        <h2>No file at hand? Try one of these</h2>
        <button className="link" onClick={renew}>Make new ones</button>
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
      {preview && <Preview file={preview} used={used.has(preview.id)} use={() => useSample(preview.id)} close={() => setPreview(null)} />}
    </section>
  )
}

function DropZone({ upload, useSample }: { upload: Upload; useSample: (id: string) => void }) {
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
    <label className={over ? 'drop over' : 'drop'} onDragOver={(event) => { event.preventDefault(); event.dataTransfer.dropEffect = 'copy'; setOver(true) }} onDragLeave={() => setOver(false)} onDrop={drop}>
        <b>Drop a results file here</b>
        <span className="soft">or click to choose one (CSV or text)</span>
        <input className="hidden" type="file" accept=".csv,.txt,.tsv,text/csv,text/plain" multiple onChange={(event) => { send(event.target.files); event.target.value = '' }} />
    </label>
  )
}

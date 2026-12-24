import type { State } from '@/lib/api'
import { statusOf } from '@/lib/status'

/** Every file and where it stands. On a phone it becomes a row you can swipe. */
export function Sidebar({ state, view, leave }: { state: State; view: string; leave: () => void }) {
  const link = (to: string) => ({ href: `#${to}`, 'aria-current': view === to ? ('page' as const) : undefined })
  return (
    <nav className="side" aria-label="Lab">
      <p className="brand">Lab Desk</p>
      <a className="add" {...link('add')}>+ Add a file</a>
      <div className="group">
        <p className="label" id="side-files">Files</p>
        {state.imports.length === 0 && <p className="soft small none">None yet</p>}
        <ul aria-labelledby="side-files">
          {state.imports.map((item) => {
            const status = statusOf(item, state)
            return (
              <li key={item.id}>
                <a {...link(`file-${item.id}`)}>
                  <span className={`dot ${status.kind}`} aria-hidden="true" />
                  <span className="text"><span className="name">{item.machine || item.name}</span><span className={`state ${status.kind}`}>{status.label}</span></span>
                </a>
              </li>
            )
          })}
        </ul>
      </div>
      <div className="group">
        <p className="label" id="side-records">Records</p>
        <ul aria-labelledby="side-records">
          <li><a {...link('samples')}><span className="name">Samples</span><span className="soft">{state.rows.length}</span></a></li>
          <li><a {...link('machines')}><span className="name">Machines it knows</span><span className="soft">{state.machines.length}</span></a></li>
        </ul>
      </div>
      <p className="who soft small">{state.name} <button className="link small" onClick={leave}>Leave</button></p>
    </nav>
  )
}

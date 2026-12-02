import { memo, useEffect, useReducer, useRef, useState } from 'react'
import { api, withToken, type Report, type RunEvent, type RunMeta } from '../api'

const MAX_LOG_LINES = 5000

interface Live {
  argv: string[]
  status: 'connecting' | 'running' | 'finished' | 'failed' | 'interrupted'
  code: number | null
  done: number
  failed: number
  total: number
  /** Hosts a worker thread is on right now, in the order they started. */
  running: Map<string, { progress: number; step: string }>
  finished: { host: string; failed: boolean }[]
  log: string[]
}

export const EMPTY: Live = {
  argv: [], status: 'connecting', code: null, done: 0, failed: 0, total: 0,
  running: new Map(), finished: [], log: [],
} // prettier-ignore

type Action = { events: RunEvent[] } | { closed: true }

export function reduce(live: Live, action: Action): Live {
  // The stream ended without an 'end' event: the server that ran it went away.
  if ('closed' in action) return live.status === 'running' ? { ...live, status: 'interrupted', running: new Map() } : live

  const next = { ...live, running: new Map(live.running), finished: [...live.finished] }
  const lines: string[] = []
  for (const event of action.events) {
    if (event.type === 'start') {
      next.argv = event.argv
      next.status = 'running'
    } else if (event.type === 'log') {
      lines.push(event.line)
    } else if (event.type === 'end') {
      next.code = event.code
      next.status = event.code === 0 ? 'finished' : 'failed'
      next.running.clear()
    } else {
      next.done = event.done
      next.failed = event.failed
      next.total = event.total
      if (event.state === 'running') {
        next.running.set(event.host, { progress: event.progress, step: event.step })
      } else {
        next.running.delete(event.host)
        next.finished.push({ host: event.host, failed: event.state === 'failed' })
      }
    }
  }
  // The same array when no line came, so a frame of progress alone does not redraw the log.
  if (lines.length) next.log = [...live.log, ...lines].slice(-MAX_LOG_LINES)
  return next
}

/** One run: followed while it is running, replayed from the server's record afterwards. */
export function RunView({ id }: { id: string }) {
  const [live, dispatch] = useReducer(reduce, EMPTY)
  const [report, setReport] = useState<Report | null>(null)
  const [missing, setMissing] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    // A replayed debug run is tens of thousands of events: apply them a frame at a time.
    let pending: RunEvent[] = []
    let frame = 0
    const flush = () => {
      frame = 0
      dispatch({ events: pending })
      pending = []
    }
    const stream = new EventSource(withToken(`/api/runs/${id}/events`))
    stream.onmessage = message => {
      pending.push(JSON.parse(message.data))
      frame ||= requestAnimationFrame(flush)
    }
    const close = () => {
      stream.close()
      if (pending.length) flush()
      dispatch({ closed: true })
    }
    stream.addEventListener('close', close)
    stream.onerror = () => {
      // Already closed: the server refused the stream (a run it does not have). Otherwise
      // the connection dropped; never let EventSource reconnect, it would replay the whole run.
      if (stream.readyState === EventSource.CLOSED) api(`/api/runs/${id}`).catch(() => setMissing(true))
      else close()
    }
    return () => {
      stream.close()
      cancelAnimationFrame(frame)
    }
  }, [id])

  const over = live.status !== 'connecting' && live.status !== 'running'
  useEffect(() => {
    if (over)
      api<{ meta: RunMeta; report: Report | null }>(`/api/runs/${id}`).then(
        run => setReport(run.report),
        (e: Error) => setError(`The report cannot be read: ${e.message}`),
      )
  }, [id, over])

  if (missing) return <p className="message bad">There is no run {id}.</p>

  let underway = live.done
  for (const host of live.running.values()) underway += host.progress
  const label = { connecting: 'loading', running: 'running', finished: 'finished', interrupted: 'interrupted',
    failed: `finished with errors (exit ${live.code})` }[live.status] // prettier-ignore

  return (
    <>
      <section className="card">
        <div className="row spread">
          <h2>Run {id}</h2>
          <span className={`pill ${live.status}`} role="status">
            {label}
          </span>
        </div>
        <p className="command">nornir-sot {live.argv.join(' ')}</p>
        <div className="counters">
          <Counter value={live.running.size} label="threads running" />
          <Counter value={live.done} label="hosts finished" />
          <Counter value={live.failed} label="failed" bad={live.failed > 0} />
          <Counter value={live.total} label="hosts in the run" />
        </div>
        <progress max={1} value={live.total ? underway / live.total : 0} aria-label="Whole run" />

        {[...live.running].map(([host, { progress, step }]) => (
          <div className="host" key={host}>
            <span className="name">{host}</span>
            <progress max={1} value={progress} aria-label={host} />
            <span className="step">{step}</span>
          </div>
        ))}
        <div className="chips" aria-label="Finished hosts">
          {live.finished.map(({ host, failed }) => (
            <span className={failed ? 'chip failed' : 'chip'} key={host}>
              {host} {failed ? 'failed' : 'done'}
            </span>
          ))}
        </div>

        <div className="row">
          {live.status === 'running' && (
            <button
              className="plain"
              type="button"
              onClick={() => api(`/api/runs/${id}/stop`, {}).catch((e: Error) => setError(`Stop failed: ${e.message}`))}
            >
              Stop
            </button>
          )}
          <a className="plain" href={withToken(`/api/runs/${id}/log`)} download>
            Export log
          </a>
          {report && (
            <a className="plain" href={withToken(`/api/runs/${id}/report`)} download>
              Export report (JSON)
            </a>
          )}
        </div>
        {error && (
          <p className="message bad" role="alert">
            {error}
          </p>
        )}
      </section>

      {report && <Results report={report} />}

      <section className="card">
        <h2>Log</h2>
        <Log lines={live.log} />
      </section>
    </>
  )
}

function Counter({ value, label, bad }: { value: number; label: string; bad?: boolean }) {
  return (
    <div>
      <b className={bad ? 'bad' : undefined}>{value}</b>
      {label}
    </div>
  )
}

/** The log, kept scrolled to the newest line unless the reader has scrolled up. */
const Log = memo(function Log({ lines }: { lines: string[] }) {
  const box = useRef<HTMLPreElement>(null)
  const pinned = useRef(true)
  useEffect(() => {
    if (pinned.current && box.current) box.current.scrollTop = box.current.scrollHeight
  }, [lines])
  return (
    <pre
      className="log"
      ref={box}
      tabIndex={0}
      aria-label="Run log"
      onScroll={e => {
        const el = e.currentTarget
        pinned.current = el.scrollTop + el.clientHeight >= el.scrollHeight - 20
      }}
    >
      {lines.join('\n')}
    </pre>
  )
})

/** What the run's report says about each device. */
function Results({ report }: { report: Report }) {
  const rows = [
    ...Object.entries(report.failed_hosts ?? {}).map(([host, entry]) => ({ host, entry, result: 'failed' })),
    ...Object.entries(report.skipped_hosts ?? {}).map(([host, entry]) => ({ host, entry, result: 'skipped' })),
    ...Object.entries(report.hosts ?? {}).map(([host, entry]) => ({ host, entry, result: 'synced' })),
  ]
  const stat = (entry: (typeof rows)[number]['entry'], key: string) => String(entry.stats?.[key] ?? '')
  return (
    <section className="card">
      <h2>Result per device</h2>
      {rows.length === 0 && <p className="message">The run reported no devices.</p>}
      {rows.length > 0 && (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Device</th>
                <th>Result</th>
                <th>Model</th>
                <th>OS version</th>
                <th>Primary IPv4</th>
                <th className="number">Interfaces</th>
                <th className="number">New</th>
                <th className="number">IPs</th>
                <th className="number">New</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(({ host, entry, result }) => (
                <tr key={`${result} ${host}`}>
                  <td>{host}</td>
                  <td className={{ failed: 'bad', skipped: 'warn', synced: 'ok' }[result]}>{result}</td>
                  <td>{entry.device?.model}</td>
                  <td>{entry.device?.os_version}</td>
                  <td>{entry.primary_ipv4}</td>
                  <td className="number">{entry.interfaces_count}</td>
                  <td className="number">{stat(entry, 'interfaces_created')}</td>
                  <td className="number">{entry.ip_addresses_count}</td>
                  <td className="number">{stat(entry, 'ip_addresses_created')}</td>
                  <td>{entry.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

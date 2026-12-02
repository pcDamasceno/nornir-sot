import { useEffect, useState } from 'react'
import { api, type RunMeta } from '../api'

export function RunsPage() {
  const [runs, setRuns] = useState<RunMeta[]>()
  const [error, setError] = useState('')

  useEffect(() => {
    api<RunMeta[]>('/api/runs').then(setRuns, (e: Error) => setError(e.message))
  }, [])

  async function remove(run: RunMeta) {
    if (!confirm(`Delete the run of ${new Date(run.started_at).toLocaleString()}, with its log and report?`)) return
    setError('')
    try {
      await api(`/api/runs/${run.id}/delete`, {})
      setRuns(current => current?.filter(r => r.id !== run.id))
    } catch (e) {
      setError((e as Error).message)
    }
  }

  if (!runs) return error ? <p className="message bad" role="alert">{error}</p> : <p className="message" role="status">Loading runs…</p>
  return (
    <section className="card">
      {error && (
        <p className="message bad" role="alert">
          {error}
        </p>
      )}
      {runs.length === 0 && (
        <div className="empty-runs">
          <h2>No runs yet</h2>
          <p>Your discovery results, logs and reports will appear here.</p>
          <a className="primary" href="#/run">New run</a>
        </div>
      )}
      {runs.length > 0 && (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Started</th>
                <th>State</th>
                <th className="number">Hosts</th>
                <th className="number">Failed</th>
                <th>Command</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {runs.map(run => (
                <tr key={run.id}>
                  <td>
                    <a href={`#/runs/${run.id}`}>{new Date(run.started_at).toLocaleString()}</a>
                  </td>
                  <td>
                    <span className={`pill ${run.state}`}>{run.state}</span>
                  </td>
                  <td className="number">
                    {run.done}/{run.total}
                  </td>
                  <td className={run.failed ? 'number bad' : 'number'}>{run.failed}</td>
                  <td className="command">nornir-sot {run.argv.join(' ')}</td>
                  <td>
                    <button
                      className="plain"
                      type="button"
                      onClick={() => remove(run)}
                      disabled={run.state === 'running'}
                      aria-label={`Delete the run of ${new Date(run.started_at).toLocaleString()}`}
                    >
                      Delete
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

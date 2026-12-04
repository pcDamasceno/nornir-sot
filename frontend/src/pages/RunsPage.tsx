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
      <Schedule argv={runs[0]?.argv ?? []} />
    </section>
  )
}

// Single-quoted for the shell; % escaped because cron turns a bare % into a newline.
const shellQuote = (arg: string) => (/^[\w@%+=:,./-]+$/.test(arg) ? arg : `'${arg.replace(/'/g, `'\\''`)}'`)
export const cronArgs = (argv: string[]) => argv.map(shellQuote).join(' ').replace(/%/g, '\\%')

function Schedule({ argv }: { argv: string[] }) {
  const args = cronArgs(argv) || '<options>'
  const unit = argv.map(shellQuote).join(' ').replace(/%/g, '%%') || '<options>' // systemd expands %
  return (
    <details className="extra-options schedule">
      <summary>Run on a schedule</summary>
      <p>
        The page has no scheduler of its own: a run is a command line plus <code>settings.yaml</code>, <code>config.yaml</code>,{' '}
        <code>inventory/</code> and <code>.env</code>, so any scheduler can start it. The examples below use the options of{' '}
        {argv.length ? 'your latest run' : 'a run (start one first, or replace <options>)'}. Replace <code>/path/to/nornir-sot</code>{' '}
        with your checkout. A file picked in the page (such as a CSV) must still exist at that path.
      </p>
      <h3>cron, command line</h3>
      <pre className="log">{`# crontab -e: every day at 02:00
0 2 * * * cd /path/to/nornir-sot/nornir_sot && /path/to/nornir-sot/.venv/bin/nornir-sot ${args} >> logs/cron.log 2>&1`}</pre>
      <h3>cron, Docker</h3>
      <pre className="log">{`# crontab -e: every day at 02:00. -T: cron has no terminal.
0 2 * * * cd /path/to/nornir-sot && docker compose run --rm -T nornir-sot ${args} >> nornir_sot/logs/cron.log 2>&1`}</pre>
      <h3>systemd timer</h3>
      <pre className="log">{`# /etc/systemd/system/nornir-sot.service
[Service]
Type=oneshot
WorkingDirectory=/path/to/nornir-sot/nornir_sot
ExecStart=/path/to/nornir-sot/.venv/bin/nornir-sot ${unit}

# /etc/systemd/system/nornir-sot.timer
[Timer]
OnCalendar=*-*-* 02:00
Persistent=true

[Install]
WantedBy=timers.target

# then: sudo systemctl enable --now nornir-sot.timer
# logs: journalctl -u nornir-sot`}</pre>
      <p>
        Scheduled runs do not appear under Runs: their output goes where you redirect it (<code>logs/cron.log</code> above). Settings and secrets saved here
        apply to the next scheduled run.
      </p>
    </details>
  )
}

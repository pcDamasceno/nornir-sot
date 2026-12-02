import { useEffect, useState } from 'react'
import { api, type State } from './api'
import { RunPage } from './pages/RunPage'
import { RunsPage } from './pages/RunsPage'
import { RunView } from './components/RunView'
import { Icon } from './components/Icon'
import { SecretsPage } from './pages/SecretsPage'
import { SettingsPage } from './pages/SettingsPage'
import { StartPage } from './pages/StartPage'

const TABS = [
  ['start', 'Start here'],
  ['run', 'New run'],
  ['runs', 'Runs'],
  ['settings', 'Settings'],
  ['secrets', 'Secrets'],
] as const

/** The page is the part of the URL after '#': '#/runs/20261201-131042'. */
function useRoute(): string[] {
  const read = () => location.hash.replace(/^#\/?/, '').split('/').filter(Boolean)
  const [route, setRoute] = useState(read)
  useEffect(() => {
    const onChange = () => setRoute(read())
    addEventListener('hashchange', onChange)
    return () => removeEventListener('hashchange', onChange)
  }, [])
  return route
}

export function App() {
  const [page = 'start', id] = useRoute()
  const [state, setState] = useState<State>()
  const [error, setError] = useState('')

  useEffect(() => {
    api<State>('/api/state').then(setState, (e: Error) => setError(e.message))
  }, [])

  return (
    <>
      <a className="skip-link" href="#workspace" onClick={event => {
        event.preventDefault()
        document.getElementById('workspace')?.focus()
      }}>Skip to content</a>
      <header className="app-header">
        <div className="header-inner">
          <a className="brand" href="#/start"><span className="brand-mark"><Icon name="network" /></span>nornir-sot</a>
          <nav aria-label="Sections">
            {TABS.map(([key, label]) => (
              <a key={key} href={`#/${key}`} aria-current={page === key ? 'page' : undefined}>
                <Icon name={key} />{label}
              </a>
            ))}
          </nav>
        </div>
      </header>
      <main id="workspace" tabIndex={-1}>
        {page !== 'start' && <h1 className="page-title">{page === 'runs' && id ? 'Run details' : TABS.find(([key]) => key === page)?.[1]}</h1>}
        {error && <p className="message bad" role="alert">{error}</p>}
        {!state && !error && page !== 'start' && <p className="message" role="status">Loading workspace…</p>}
        {/* Kept mounted while hidden, so leaving the tab keeps the options and unsaved YAML. */}
        {state && (
          <div hidden={page !== 'run'}>
            <RunPage options={state.options} />
          </div>
        )}
        {page === 'start' && <StartPage />}
        {state && page === 'runs' && (id ? <RunView key={id} id={id} /> : <RunsPage />)}
        {state && (
          <div hidden={page !== 'settings'}>
            <SettingsPage state={state} />
          </div>
        )}
        {state && page === 'secrets' && <SecretsPage envFile={state.env_file} />}
      </main>
    </>
  )
}

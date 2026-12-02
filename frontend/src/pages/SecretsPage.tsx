import { useEffect, useState, type FormEvent } from 'react'
import { api, type Secrets } from '../api'

type Message = { text: string; bad?: boolean }

export function SecretsPage({ envFile }: { envFile: string }) {
  const [secrets, setSecrets] = useState<Secrets>()
  const [engine, setEngine] = useState('env')
  const [config, setConfig] = useState<Record<string, string>>({})
  const [typed, setTyped] = useState<Record<string, string>>({})
  const [engineMessage, setEngineMessage] = useState<Message>()
  const [message, setMessage] = useState<Message>()

  const show = (next: Secrets) => {
    setSecrets(next)
    // An unknown SECRET_ENGINE in .env comes back with an error; offer the default to fix it.
    setEngine(next.engines[next.engine] ? next.engine : 'env')
    setConfig({})
    setTyped({})
  }
  useEffect(() => {
    api<Secrets>('/api/secrets').then(show, (e: Error) => setMessage({ text: e.message, bad: true }))
  }, [])

  if (!secrets) return message ? <p className="message bad" role="alert">{message.text}</p> : <p className="message" role="status">Loading credentials…</p>

  async function saveEngine(event: FormEvent) {
    event.preventDefault()
    try {
      const next = await api<Secrets>('/api/secrets/engine', { engine, config })
      show(next)
      setEngineMessage(next.error ? undefined : { text: `Using ${next.engines[next.engine].label}.` })
    } catch (e) {
      setEngineMessage({ text: (e as Error).message, bad: true })
    }
  }

  async function saveSecrets(event: FormEvent) {
    event.preventDefault()
    try {
      show(await api<Secrets>('/api/secrets', typed))
      setMessage({ text: 'Saved.' })
    } catch (e) {
      setMessage({ text: (e as Error).message, bad: true })
    }
  }

  const secretInput = (key: string, label: string, secret: boolean) => (
    <label className="field" key={key}>
      <span className="title">
        {label} <code>{key}</code>
      </span>
      <input
        type={secret ? 'password' : 'text'}
        autoComplete="new-password"
        placeholder={secrets.set[key] ? 'set: leave empty to keep it' : 'not set'}
        value={typed[key] ?? ''}
        onChange={e => setTyped({ ...typed, [key]: e.target.value })}
      />
    </label>
  )

  return (
    <div className="narrow">
      <form className="card" onSubmit={saveEngine}>
        <h2>Secret engine</h2>
        <p className="message">
          Where the secrets below are kept. A run reads them from there when it starts; a variable set in the real
          environment still wins. The engine's own settings are stored in {envFile}.
        </p>
        <label className="field">
          <span className="title">Engine</span>
          <select value={engine} onChange={e => setEngine(e.target.value)}>
            {Object.entries(secrets.engines).map(([name, { label }]) => (
              <option key={name} value={name}>
                {label}
              </option>
            ))}
          </select>
        </label>
        {secrets.engines[engine].fields.map(field => (
          <label className="field" key={field.key}>
            <span className="title">
              {field.label} <code>{field.key}</code>
            </span>
            <input
              type={field.secret ? 'password' : 'text'}
              autoComplete="new-password"
              placeholder={field.secret ? (field.set ? 'set: leave empty to keep it' : 'not set') : field.default}
              value={config[field.key] ?? field.value}
              onChange={e => setConfig({ ...config, [field.key]: e.target.value })}
            />
          </label>
        ))}
        <div className="row">
          <button className="primary" type="submit">
            Use this engine
          </button>
          {engineMessage && (
            <span className={engineMessage.bad ? 'message bad' : 'message ok'} role="status">
              {engineMessage.text}
            </span>
          )}
        </div>
        {secrets.error && (
          <p className="message bad" role="alert">
            {secrets.engines[secrets.engine]?.label ?? secrets.engine} cannot be read: {secrets.error}
          </p>
        )}
      </form>

      <form className="card" onSubmit={saveSecrets}>
        <h2>Sources of truth and default credentials</h2>
        <p className="message">Stored values are never sent back to this page.</p>
        {secrets.fields.map(field => secretInput(field.key, field.label, field.secret))}

        <h2 className="spaced">Credentials per inventory group</h2>
        {secrets.groups.length === 0 && <p className="message">The inventory has no groups.</p>}
        {secrets.groups.map(group => (
          <fieldset className="pair" key={group.name}>
            <legend>{group.name}</legend>
            {secretInput(group.username, 'Username', false)}
            {secretInput(group.password, 'Password', true)}
          </fieldset>
        ))}

        <div className="row">
          <button className="primary" type="submit">
            Save secrets
          </button>
          {message && (
            <span className={message.bad ? 'message bad' : 'message ok'} role="status">
              {message.text}
            </span>
          )}
        </div>
      </form>
    </div>
  )
}

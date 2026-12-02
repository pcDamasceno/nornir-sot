import { useState } from 'react'
import { api, type State } from '../api'

export function SettingsPage({ state }: { state: State }) {
  const [text, setText] = useState(state.settings)
  const [message, setMessage] = useState<{ text: string; bad?: boolean }>()

  async function save() {
    try {
      await api('/api/settings', { text })
      setMessage({ text: 'Saved. The next run uses it.' })
    } catch (e) {
      setMessage({ text: (e as Error).message, bad: true })
    }
  }

  return (
    <section className="card">
      <h2>settings.yaml</h2>
      <p className="message">{state.settings_file}</p>
      <label className="field">
        <span className="title">Every setting, with its explanation in the comment above it</span>
        <textarea className="yaml" spellCheck={false} value={text} onChange={e => setText(e.target.value)} />
      </label>
      <div className="row">
        <button className="primary" type="button" onClick={save}>
          Save settings
        </button>
        {message && (
          <span className={message.bad ? 'message bad' : 'message ok'} role="status">
            {message.text}
          </span>
        )}
      </div>
    </section>
  )
}

import { useEffect, useState } from 'react'
import { api, type Option, type Values } from '../api'
import { Icon } from './Icon'

interface Props {
  options: Option[]
  values: Values
  /** undefined takes the option out of the run. */
  onChange: (dest: string, value: Values[string] | undefined) => void
}

// Each inventory source, and the fields that make sense with it. Picking one clears
// the others' fields, so a filter left over from NetBox does not narrow a CSV run.
const SOURCES = [
  { key: 'yaml', label: 'YAML inventory', text: 'The devices in inventory/hosts.yaml.', fields: ['hosts'] },
  { key: 'netbox', label: 'NetBox', text: 'Devices already in NetBox, chosen by site, location, platform or name. Needs the NetBox URL and token in Secrets.', fields: ['filter_site', 'filter_location', 'filter_platform', 'filter_device'] },
  { key: 'infrahub', label: 'Infrahub', text: 'Devices already in Infrahub, found with the infrahub_inventory setting. Needs the Infrahub address and token in Secrets.', fields: ['hosts'] },
  { key: 'csv', label: 'CSV file', text: 'A spreadsheet export with a name, management IP and platform column.', fields: ['hosts'] },
  { key: 'database', label: 'SQLite database', text: 'A table of devices in a SQLite file on this machine.', fields: ['from_path', 'from_columns', 'hosts'] },
  { key: 'device', label: 'One new device', text: 'A single device by name, IP and platform, without editing any inventory.', fields: ['device_name', 'device_ip', 'device_platform'] },
]
const SOURCE_FIELDS = [...new Set(SOURCES.flatMap(s => s.fields)), 'source', 'from_path', 'from_columns']

// Per destination: what to explain, and its fields. A plugin sink gets the shared ones.
const SINKS: Record<string, { label: string; summary: string; text: string; fields: string[] }> = {
  netbox: { label: 'NetBox', summary: 'Create and update devices, interfaces, IPs and VRFs.', text: 'Uses the NetBox URL and API token from Secrets. Set a branch to review the changes in NetBox before merging them.', fields: ['netbox_branch', 'site_name', 'device_role', 'create_cables', 'no_update_existing'] },
  infrahub: { label: 'Infrahub', summary: 'Write into your own schema, through a YAML mapping.', text: 'Uses the Infrahub address and API token from Secrets. The mapping file says which of your schema\'s nodes each discovered item becomes: start from examples/infrahub/mapping.yaml. The branch must already exist.', fields: ['infrahub_branch', 'infrahub_mapping', 'site_name', 'device_role'] },
}
const SHARED_SINK_FIELDS = ['site_name', 'device_role']
const SINK_FIELDS = [...new Set(Object.values(SINKS).flatMap(s => s.fields))]
const GUIDED = new Set(['From', 'To', 'One new device'])

/** The command line as a form: guided steps for where devices come from and go to, then the rest by group. */
export function OptionForm({ options, values, onChange }: Props) {
  const byDest = new Map(options.map(option => [option.dest, option]))
  const groups = new Map<string, Option[]>()
  for (const option of options) {
    if (!GUIDED.has(option.group)) groups.set(option.group, [...(groups.get(option.group) ?? []), option])
  }
  const field = (dest: string) => {
    const option = byDest.get(dest)
    return option && <Field key={dest} option={option} value={values[dest]} onChange={onChange} />
  }

  // The card the user picked; a fresh page starts on what the values already say.
  const [source, setSource] = useState(() => (values.device_name ? 'device' : (values.source as string) || 'yaml'))
  const pickSource = (key: string) => {
    for (const dest of SOURCE_FIELDS) if (values[dest] !== undefined) onChange(dest, undefined)
    if (key !== 'device') onChange('source', key)
    setSource(key)
  }
  const sinks = byDest.get('sink')?.choices ?? []
  const sink = (values.sink as string) || (sinks.includes('netbox') ? 'netbox' : sinks[0])
  // Named on the command line, so settings' or SINK's default cannot run a destination the page does not show.
  useEffect(() => {
    if (!values.sink && sink) onChange('sink', sink)
  }, [values.sink, sink, onChange])
  const pickSink = (key: string) => {
    for (const dest of SINK_FIELDS) if (values[dest] !== undefined) onChange(dest, undefined)
    onChange('sink', key)
  }
  const chosenSource = SOURCES.find(s => s.key === source) ?? SOURCES[0]

  return (
    <>
      <section className="card step">
        <h2><span className="step-number">1</span>Where are the devices?</h2>
        <Cards
          legend="Inventory source"
          name="source"
          cards={SOURCES.map(s => ({ key: s.key, label: s.label, text: s.text }))}
          chosen={source}
          onPick={pickSource}
        />
        <div className="option-fields">
          {source === 'csv' && <CsvPicker values={values} onChange={onChange} />}
          {chosenSource.fields.map(field)}
        </div>
      </section>

      <section className="card step">
        <h2><span className="step-number">2</span>Where should the results go?</h2>
        <Cards
          legend="Destination"
          name="sink"
          cards={sinks.map(key => ({ key, label: SINKS[key]?.label ?? key, text: SINKS[key]?.summary ?? 'An installed sink plugin.' }))}
          chosen={sink}
          onPick={pickSink}
        />
        <p className="message">{SINKS[sink]?.text}</p>
        <div className="option-fields">{(SINKS[sink]?.fields ?? SHARED_SINK_FIELDS).map(field)}</div>
        <SinkCheck values={values} sink={sink} />
      </section>

      <h2 className="step-heading"><span className="step-number">3</span>Adjust the run (optional)</h2>
      {[...groups].map(([group, members]) => (
        <details className="card option-group" key={group}>
          <summary>{group}<Icon name="chevron" /></summary>
          <div className="option-fields">{members.map(option => field(option.dest))}</div>
        </details>
      ))}
    </>
  )
}

/** A choice of one, drawn as cards: radio buttons underneath, so keyboards and screen readers get a plain radio group. */
function Cards(props: { legend: string; name: string; cards: { key: string; label: string; text: string }[]; chosen: string; onPick: (key: string) => void }) {
  return (
    <fieldset className="choice-cards">
      <legend className="visually-hidden">{props.legend}</legend>
      {props.cards.map(card => (
        <label key={card.key} className={card.key === props.chosen ? 'choice-card chosen' : 'choice-card'}>
          <input type="radio" name={props.name} checked={card.key === props.chosen} onChange={() => props.onPick(card.key)} />
          <strong>{card.label}</strong>
          {card.text && <small>{card.text}</small>}
        </label>
      ))}
    </fieldset>
  )
}

/** Opens the destination the way a run would, so a wrong token, branch or mapping shows up before any device is touched. */
function SinkCheck({ values, sink }: { values: Values; sink: string }) {
  const [result, setResult] = useState<{ ok: boolean; text: string }>()
  const [busy, setBusy] = useState(false)
  useEffect(() => setResult(undefined), [values]) // an answer is about the options it was asked with

  async function check() {
    setBusy(true)
    try {
      await api('/api/check', values)
      setResult({ ok: true, text: `Connected. The ${sink} destination accepts this run.` })
    } catch (e) {
      setResult({ ok: false, text: (e as Error).message })
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="sink-check">
      <button className="plain" type="button" onClick={check} disabled={busy}>
        {busy ? 'Checking…' : 'Check connection'}
      </button>
      <small>Logs in and checks the branch{sink === 'infrahub' ? ' and the mapping against your schema' : ''}. Connects to no device.</small>
      {result && (
        <p className={'message lines ' + (result.ok ? 'ok' : 'bad')} role={result.ok ? 'status' : 'alert'}>
          {result.text}
        </p>
      )}
    </div>
  )
}

function Field({ option, value, onChange }: { option: Option; value: Values[string]; onChange: Props['onChange'] }) {
  const set = (next: Values[string]) => onChange(option.dest, next)
  const title = (
    <span className="title">
      {option.dest.replaceAll('_', ' ')} <code>{option.flag}</code>
    </span>
  )
  const help = <small>{option.help}</small>

  if (option.kind === 'flag') {
    return (
      <label className="field">
        <span className="choice">
          <input type="checkbox" checked={value === true} onChange={e => set(e.target.checked)} />
          {title}
        </span>
        {help}
      </label>
    )
  }

  if (option.kind === 'list' && option.choices.length) {
    const chosen = Array.isArray(value) ? value : []
    return (
      <fieldset>
        <legend>{title}</legend>
        {help}
        {option.choices.map(choice => (
          <label className="choice" key={choice}>
            <input
              type="checkbox"
              checked={chosen.includes(choice)}
              onChange={e => set(e.target.checked ? [...chosen, choice] : chosen.filter(c => c !== choice))}
            />
            {choice}
          </label>
        ))}
      </fieldset>
    )
  }

  if (option.kind === 'optional') {
    // On by itself (true), or with a path (a string).
    const on = value !== undefined && value !== false
    return (
      <label className="field">
        <span className="choice">
          <input type="checkbox" checked={on} onChange={e => set(e.target.checked)} />
          {title}
        </span>
        {on && (
          <input
            type="text"
            placeholder="path (empty: named automatically)"
            value={typeof value === 'string' ? value : ''}
            onChange={e => set(e.target.value || true)}
          />
        )}
        {help}
      </label>
    )
  }

  const text = Array.isArray(value) ? value.join(' ') : typeof value === 'string' ? value : ''
  return (
    <label className="field">
      {title}
      {option.choices.length ? (
        <select value={text} onChange={e => set(e.target.value)}>
          <option value="">{option.default ? `Default (${option.default})` : 'Use default'}</option>
          {option.choices.map(choice => (
            <option key={choice}>{choice}</option>
          ))}
        </select>
      ) : (
        <input
          type="text"
          value={text}
          placeholder={option.kind === 'list' ? 'one or more, separated by spaces' : option.default}
          onChange={e => set(e.target.value)}
        />
      )}
      {help}
    </label>
  )
}

// What a run reads from each row, and the header a CSV most likely gives it.
const FIELDS = [
  { field: 'name', label: 'Device name', guesses: ['name', 'hostname', 'device'] },
  { field: 'ip', label: 'Management IP', guesses: ['ip', 'ip_address', 'primary_ip', 'primary_ipv4', 'mgmt_ip'] },
  { field: 'platform', label: 'Platform', guesses: ['platform', 'os', 'device_platform'] },
]
const key = (column: string) => column.trim().toLowerCase().replaceAll(' ', '_')

/** "name=Host" etc., the --from-columns values for these choices. */
export const columnValues = (chosen: Record<string, string>) =>
  FIELDS.filter(f => chosen[f.field]).map(f => `${f.field}=${chosen[f.field]}`)

export function guessColumns(columns: string[]): Record<string, string> {
  return Object.fromEntries(
    FIELDS.map(f => [f.field, columns.find(c => f.guesses.includes(key(c))) ?? '']),
  )
}

/**
 * Picks a CSV on this computer: the server keeps a copy, --from-path names it,
 * and the user says which of its columns holds each field (--from-columns).
 */
function CsvPicker({ values, onChange }: { values: Values; onChange: Props['onChange'] }) {
  const [columns, setColumns] = useState<string[]>([])
  const [error, setError] = useState('')
  const chosen = Object.fromEntries(
    (Array.isArray(values.from_columns) ? values.from_columns : []).map(v => [v.split('=')[0], v.slice(v.indexOf('=') + 1)]),
  )

  async function pick(file: File | undefined) {
    if (!file) return
    setError('')
    setColumns([])
    try {
      const uploaded = await api<{ path: string; columns: string[] }>('/api/upload', {
        name: file.name,
        text: await file.text(),
      })
      setColumns(uploaded.columns)
      onChange('source', 'csv')
      onChange('from_path', uploaded.path)
      onChange('from_columns', columnValues(guessColumns(uploaded.columns)))
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <fieldset>
      <legend>
        <span className="title">CSV file from this computer</span>
      </legend>
      <small>
        Upload your device list, then check the suggested columns for device name, management IP and platform.
      </small>
      <input type="file" accept=".csv,text/csv" aria-label="Pick a CSV file" onChange={e => pick(e.target.files?.[0])} />
      {error && (
        <small className="bad" role="alert">
          {error}
        </small>
      )}
      {columns.length > 0 &&
        FIELDS.map(f => (
          <label className="field" key={f.field}>
            <span className="title">{f.label}</span>
            <select
              value={chosen[f.field] ?? ''}
              onChange={e => onChange('from_columns', columnValues({ ...chosen, [f.field]: e.target.value }))}
            >
              <option value="">(pick a column)</option>
              {columns.map(column => (
                <option key={column}>{column}</option>
              ))}
            </select>
            {chosen[f.field] ? (
              <small>Looked for a column named {f.guesses.join(', ')}.</small>
            ) : (
              <small className="bad" role="alert">
                No column named {f.guesses.join(', ')} in this file: pick the one that holds the {f.label.toLowerCase()}.
              </small>
            )}
          </label>
        ))}
    </fieldset>
  )
}

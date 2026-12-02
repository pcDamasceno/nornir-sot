import { useCallback, useState } from 'react'
import { api, type Device, type Option, type RunMeta, type Values } from '../api'
import { OptionForm } from '../components/OptionForm'

export function RunPage({ options }: { options: Option[] }) {
  const [values, setValues] = useState<Values>({})
  const [devices, setDevices] = useState<Device[]>()
  const [skipped, setSkipped] = useState<Record<string, string>>({})
  const [invalid, setInvalid] = useState<Record<string, string>>({})
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const change = useCallback((dest: string, value: Values[string] | undefined) => {
    setDevices(undefined) // the preview showed what the old options select
    setSkipped({})
    setInvalid({})
    setValues(current => {
      const { [dest]: _, ...rest } = current
      return value === undefined ? rest : { ...rest, [dest]: value }
    })
  }, [])

  async function preview() {
    setBusy(true)
    setError('')
    try {
      const preview = await api<{ hosts: Device[]; skipped?: Record<string, string>; invalid?: Record<string, string> }>(
        '/api/preview',
        values,
      )
      setDevices(preview.hosts)
      setSkipped(preview.skipped ?? {})
      setInvalid(preview.invalid ?? {})
      const hosts = preview.hosts
      setPicked(new Set(hosts.map(host => host.name)))
    } catch (e) {
      setDevices(undefined)
      setSkipped({})
      setInvalid({})
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  async function start(selection: Values) {
    setError('')
    try {
      const run = await api<RunMeta>('/api/runs', selection)
      location.hash = `#/runs/${run.id}`
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <div className="columns">
      <div>
        <OptionForm options={options} values={values} onChange={change} />
      </div>

      <div className="sticky">
        <section className="card">
          <h2>Device preview</h2>
          <p className="message">
            Review the inventory and choose which devices to include. Previewing reads the list without connecting to devices.
          </p>
          <div className="row">
            <button className="plain" type="button" onClick={preview} disabled={busy}>
              {busy ? 'Loading devices…' : 'Preview devices'}
            </button>
            <button
              className="primary"
              type="button"
              onClick={() => start(narrowed(values, devices, picked))}
              disabled={(devices !== undefined && picked.size === 0) || Object.keys(invalid).length > 0}
            >
              {devices ? `Start discovery on ${picked.size} device${picked.size === 1 ? '' : 's'}` : 'Start discovery'}
            </button>
          </div>
          {error && (
            <p className="message bad lines" role="alert">
              {error}
            </p>
          )}
          {Object.keys(invalid).length > 0 && (
            <p className="message bad" role="alert">
              {Object.keys(invalid).length} row{Object.keys(invalid).length === 1 ? '' : 's'} of the file need a valid IP
              address (10.0.0.1 or 10.0.0.1/24) before a run will start: marked in red below.
            </p>
          )}
          {devices && (
            <DeviceTable devices={devices} skipped={skipped} invalid={invalid} picked={picked} onPick={setPicked} />
          )}
        </section>
      </div>
    </div>
  )
}

/**
 * Narrowing to the ticked devices is the option the command line has for it:
 * --filter-device for an inventory read from NetBox, --hosts for any other
 * (the rule in discovery.py's argument checks).
 */
export function narrowed(values: Values, devices: Device[] | undefined, picked: Set<string>): Values {
  if (!devices || picked.size === devices.length) return values
  const dest = values.source === 'netbox' || isNetboxFiltered(values) ? 'filter_device' : 'hosts'
  return { ...values, [dest]: [...picked] }
}

const isNetboxFiltered = (values: Values) =>
  ['filter_site', 'filter_location', 'filter_platform', 'filter_device'].some(dest => {
    const value = values[dest]
    return Array.isArray(value) ? value.length > 0 : Boolean(value)
  })

/** A device the run leaves out, shown as a row of its own so it is not silently missing. */
interface LeftOut {
  name: string
  why: string
  fix: boolean // the file must change before a run starts
}

export function DeviceTable(props: {
  devices: Device[]
  skipped: Record<string, string>
  invalid: Record<string, string>
  picked: Set<string>
  onPick: (picked: Set<string>) => void
}) {
  const { devices, skipped, invalid, picked, onPick } = props
  const leftOut: LeftOut[] = [
    // "row 5 (DC02-PE-LL3-02)" → the device name, with the row kept in the reason.
    ...Object.entries(invalid).map(([row, why]) => ({
      name: row.match(/^row \d+ \((.*)\)$/)?.[1] ?? row,
      why: `${row.split(' (')[0]} of the file: ${why}. Fix it before starting.`,
      fix: true,
    })),
    ...Object.entries(skipped).map(([name, why]) => ({ name, why: `Skipped: ${why}`, fix: false })),
  ]
  if (!devices.length && !leftOut.length) return <p className="message">No device matches.</p>

  const toggle = (name: string) => {
    const next = new Set(picked)
    if (!next.delete(name)) next.add(name)
    onPick(next)
  }
  const all = devices.length > 0 && picked.size === devices.length

  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            <th className="number">#</th>
            <th>
              <input
                type="checkbox"
                aria-label="Select all devices"
                checked={all}
                disabled={!devices.length}
                onChange={() => onPick(new Set(all ? [] : devices.map(d => d.name)))}
              />
            </th>
            <th>Device</th>
            <th>Status</th>
            <th>Address</th>
            <th>Site</th>
            <th>Platform</th>
            <th>Collector</th>
            <th>Groups</th>
          </tr>
        </thead>
        <tbody>
          {devices.map((device, index) => (
            <tr key={device.name}>
              <td className="number">{index + 1}</td>
              <td>
                <input
                  type="checkbox"
                  aria-label={`Include ${device.name}`}
                  checked={picked.has(device.name)}
                  onChange={() => toggle(device.name)}
                />
              </td>
              <td>{device.name}</td>
              <td className={picked.has(device.name) ? 'ok' : 'warn'}>
                {picked.has(device.name) ? 'Included' : 'Left out by you'}
              </td>
              <td>{device.address}</td>
              <td>{device.site}</td>
              <td>{device.platform}</td>
              <td>{device.collector}</td>
              <td>{device.groups.join(', ')}</td>
            </tr>
          ))}
          {leftOut.map((row, index) => (
            <tr key={`left-out-${row.name}-${index}`}>
              <td className="number">{devices.length + index + 1}</td>
              <td>
                <input type="checkbox" aria-label={`${row.name} cannot be included`} checked={false} disabled />
              </td>
              <td>{row.name}</td>
              <td className={row.fix ? 'bad' : 'warn'} colSpan={6}>
                {row.why}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

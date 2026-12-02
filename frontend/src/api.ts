// The token arrives in the URL nornir-sot-web printed. Keep it for this tab and
// take it out of the address bar, so it is not left in a bookmark or a screenshot.
const params = new URLSearchParams(location.search)
const token = params.get('token') ?? sessionStorage.getItem('token') ?? ''
sessionStorage.setItem('token', token)
if (params.has('token')) history.replaceState(null, '', location.pathname + location.hash)

export async function api<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { 'X-Token': token, 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!response.ok) {
    const text = await response.text()
    let message = text
    try {
      message = JSON.parse(text).detail ?? text
    } catch {
      // a plain-text reason
    }
    throw new Error(typeof message === 'string' ? message : response.statusText)
  }
  return response.json()
}

/** For EventSource and download links, which cannot send a header. */
export const withToken = (path: string) => `${path}?token=${encodeURIComponent(token)}`

export type Values = Record<string, string | boolean | string[]>

export interface Option {
  dest: string
  flag: string
  kind: 'flag' | 'optional' | 'list' | 'text'
  choices: string[]
  help: string
  default: string
  group: string
}

export interface State {
  options: Option[]
  settings: string
  settings_file: string
  env_file: string
}

export interface Device {
  name: string
  address: string | null
  platform: string | null
  site: string | null
  groups: string[]
  collector: string
}

export interface RunMeta {
  id: string
  argv: string[]
  started_at: string
  finished_at: string | null
  state: 'running' | 'finished' | 'failed' | 'interrupted'
  exit_code: number | null
  done: number
  failed: number
  total: number
}

export type RunEvent =
  | { type: 'start'; argv: string[] }
  | { type: 'log'; line: string }
  | { type: 'end'; code: number }
  | {
      type: 'progress'
      host: string
      state: 'running' | 'done' | 'failed'
      step: string
      progress: number
      done: number
      failed: number
      total: number
      running: number
    }

interface HostReport {
  reason?: string
  device?: { model?: string; vendor?: string; os_version?: string; device_type?: string }
  primary_ipv4?: string | null
  interfaces_count?: number
  ip_addresses_count?: number
  stats?: Record<string, unknown>
}

export interface Report {
  totals: Record<string, number>
  hosts: Record<string, HostReport>
  failed_hosts: Record<string, HostReport>
  /** In the inventory source but never collected; only a reason. Absent in older reports. */
  skipped_hosts?: Record<string, HostReport>
}

export interface EngineField {
  key: string
  label: string
  secret: boolean
  default: string
  value: string
  set: boolean
}

export interface Secrets {
  engine: string
  error: string | null
  engines: Record<string, { label: string; fields: EngineField[] }>
  fields: { key: string; label: string; secret: boolean }[]
  set: Record<string, boolean>
  groups: { name: string; username: string; password: string }[]
}

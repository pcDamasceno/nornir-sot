import { describe, expect, it, vi } from 'vitest'

// api.ts reads the token from the address and the tab's storage when it loads.
vi.hoisted(() => {
  const store = new Map<string, string>()
  Object.assign(globalThis, {
    location: { search: '', pathname: '/', hash: '' },
    history: { replaceState() {} },
    sessionStorage: { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => store.set(k, v) },
  })
})

import type { Device, RunEvent } from './api'
import { EMPTY, reduce } from './components/RunView'
import { narrowed } from './pages/RunPage'
import { cronArgs } from './pages/RunsPage'
import { columnValues, guessColumns } from './components/OptionForm'

const devices = ['r1', 'r2', 'r3'].map(name => ({ name }) as Device)

describe('narrowed: which devices a run is limited to', () => {
  it('leaves the options alone without a preview or with every device ticked', () => {
    expect(narrowed({ hosts: 'r1 r2 r3' }, undefined, new Set())).toEqual({ hosts: 'r1 r2 r3' })
    expect(narrowed({}, devices, new Set(['r1', 'r2', 'r3']))).toEqual({})
  })

  it('uses --hosts for an inventory that is not NetBox', () => {
    expect(narrowed({ source: 'yaml' }, devices, new Set(['r2']))).toEqual({ source: 'yaml', hosts: ['r2'] })
  })

  it('uses --filter-device for NetBox, named or implied by a filter', () => {
    expect(narrowed({ source: 'netbox' }, devices, new Set(['r1']))).toEqual({ source: 'netbox', filter_device: ['r1'] })
    expect(narrowed({ filter_site: ['dc2'] }, devices, new Set(['r1']))).toEqual({
      filter_site: ['dc2'],
      filter_device: ['r1'],
    })
    // An empty filter does not make it NetBox.
    expect(narrowed({ filter_site: [] }, devices, new Set(['r1']))).toEqual({ filter_site: [], hosts: ['r1'] })
  })
})

describe('reduce: what the run view shows from the events', () => {
  const progress = (host: string, state: 'running' | 'done' | 'failed', done = 0, failed = 0): RunEvent => ({
    type: 'progress', host, state, step: 'facts', progress: 0.5, done, failed, total: 2, running: 1,
  }) // prettier-ignore

  it('follows a run from start to end', () => {
    let live = reduce(EMPTY, { events: [{ type: 'start', argv: ['--debug'] }, progress('r1', 'running')] })
    expect(live.status).toBe('running')
    expect([...live.running.keys()]).toEqual(['r1'])

    live = reduce(live, { events: [progress('r1', 'done', 1), progress('r2', 'failed', 1, 1), { type: 'end', code: 1 }] })
    expect(live).toMatchObject({ status: 'failed', code: 1, done: 1, failed: 1, total: 2 })
    expect(live.finished).toEqual([{ host: 'r1', failed: false }, { host: 'r2', failed: true }])
    expect(live.running.size).toBe(0)
  })

  it('marks a run whose stream stopped without an end as interrupted, with nothing running', () => {
    const live = reduce(reduce(EMPTY, { events: [{ type: 'start', argv: [] }, progress('r1', 'running')] }), { closed: true })
    expect(live.status).toBe('interrupted')
    expect(live.running.size).toBe(0)
  })

  it('keeps the log array when no line came, and only the newest lines', () => {
    const started = reduce(EMPTY, { events: [{ type: 'start', argv: [] }, { type: 'log', line: 'a' }] })
    expect(reduce(started, { events: [progress('r1', 'running')] }).log).toBe(started.log)

    const many = Array.from({ length: 5001 }, (_, i): RunEvent => ({ type: 'log', line: String(i) }))
    const log = reduce(started, { events: many }).log
    expect(log.length).toBe(5000)
    expect(log.at(-1)).toBe('5000')
  })
})

describe('guessColumns: a CSV header mapped onto --from-columns', () => {
  it('finds a NetBox export\'s columns and leaves unknown ones unpicked', () => {
    const chosen = guessColumns(['Name', 'Site', 'IP Address', 'Type'])
    expect(chosen).toEqual({ name: 'Name', ip: 'IP Address', platform: '' })
    expect(columnValues(chosen)).toEqual(['name=Name', 'ip=IP Address'])
  })
})

describe('cronArgs', () => {
  it('quotes for the shell and escapes % for cron', () => {
    expect(cronArgs(['--hosts', 'r1', 'r2', '--filter-site', "Bob's lab", '--x', '50%'])).toBe(
      "--hosts r1 r2 --filter-site 'Bob'\\''s lab' --x 50\\%",
    )
  })
})

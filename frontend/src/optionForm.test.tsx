import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'

vi.hoisted(() => {
  const store = new Map<string, string>()
  Object.assign(globalThis, {
    location: { search: '', pathname: '/', hash: '' },
    history: { replaceState() {} },
    sessionStorage: { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => store.set(k, v) },
  })
})

import type { Option, Values } from './api'
import { OptionForm } from './components/OptionForm'

const option = (dest: string, group: string, choices: string[] = []): Option => ({
  dest, flag: '--' + dest.replaceAll('_', '-'), kind: 'text', choices, help: '', default: '', group,
})
const options = [
  option('source', 'From', ['yaml', 'netbox', 'infrahub', 'csv', 'database']),
  option('hosts', 'From'), option('filter_site', 'From'),
  option('device_ip', 'One new device'),
  option('sink', 'To', ['netbox', 'infrahub']), option('netbox_branch', 'To'),
  option('infrahub_mapping', 'To'), option('collector', 'Collect'),
]
const form = (values: Values) => renderToStaticMarkup(<OptionForm options={options} values={values} onChange={() => {}} />)

describe('OptionForm: each choice shows only the fields that go with it', () => {
  it('shows NetBox filters for a NetBox inventory, not the host list', () => {
    const html = form({ source: 'netbox' })
    expect(html).toContain('--filter-site')
    expect(html).not.toContain('--hosts')
  })

  it('shows the device fields for one new device', () => {
    expect(form({ device_name: 'r9' })).toContain('--device-ip')
  })

  it('shows the Infrahub mapping, not the NetBox branch, for Infrahub', () => {
    const html = form({ sink: 'infrahub' })
    expect(html).toContain('--infrahub-mapping')
    expect(html).not.toContain('--netbox-branch')
    expect(html).toContain('Check connection')
  })

  it('keeps the other groups under the optional step', () => {
    expect(form({})).toContain('--collector')
  })
})

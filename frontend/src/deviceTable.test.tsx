import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'

// api.ts reads the token from the address and the tab's storage when it loads.
vi.hoisted(() => {
  const store = new Map<string, string>()
  Object.assign(globalThis, {
    location: { search: '', pathname: '/', hash: '' },
    history: { replaceState() {} },
    sessionStorage: { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => store.set(k, v) },
  })
})

import type { Device } from './api'
import { DeviceTable } from './pages/RunPage'

describe('DeviceTable: every device of the source has a numbered row', () => {
  it('shows a device to fix and a skipped one as rows of their own', () => {
    const r1 = { name: 'r1', address: '10.0.0.1', site: 'lab', platform: 'ios', collector: 'napalm', groups: ['ios'] }
    const html = renderToStaticMarkup(
      <DeviceTable
        devices={[r1 as Device]}
        skipped={{ 'LB-DC2': "platform 'JUNK' → no inventory group" }}
        invalid={{ 'row 5 (DC02-PE-LL3-02)': 'no IP' }}
        picked={new Set(['r1'])}
        onPick={() => {}}
      />,
    )
    const rows = html.split('<tr>').slice(2) // after the header
    expect(rows).toHaveLength(3)
    expect(rows[0]).toContain('>1<')
    expect(rows[0]).toContain('Included')
    expect(rows[1]).toContain('>2<')
    expect(rows[1]).toContain('>DC02-PE-LL3-02<')
    expect(rows[1]).toContain('row 5 of the file: no IP. Fix it before starting.')
    expect(rows[2]).toContain('>3<')
    expect(rows[2]).toContain('Skipped: platform &#x27;JUNK&#x27; → no inventory group')
  })
})

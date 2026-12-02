import { Icon } from '../components/Icon'
import { NetworkIllustration } from '../components/NetworkIllustration'

const setup = [
  { page: 'secrets', icon: 'secrets', title: 'Connect your accounts', text: 'Add device credentials and the API token for your source of truth.' },
  { page: 'settings', icon: 'settings', title: 'Review defaults', text: 'Choose the site and role to use when discovery finds a new device.' },
  { page: 'run', icon: 'network', title: 'Choose your devices', text: 'Pick an inventory and preview which devices to include in your run.' },
] as const

export function StartPage() {
  return (
    <>
      <section className="discovery-hero">
        <div className="hero-copy">
          <h1>Network discovery</h1>
          <p>Collect facts from your devices over SSH and sync your network inventory to NetBox or Infrahub.</p>
          <div className="hero-actions">
            <a className="hero-primary" href="#/run"><Icon name="run" /> New run</a>
            <a className="hero-secondary" href="#/runs">View runs <Icon name="arrow" /></a>
          </div>
        </div>
        <NetworkIllustration />
      </section>

      <section className="home-section">
        <h2>Before your first run</h2>
        <div className="setup-grid">
          {setup.map(({ page, icon, title, text }) => (
            <a className={'setup-card ' + page} href={'#/' + page} key={page}>
              <span className="tile-icon"><Icon name={icon} /></span>
              <Icon name="arrow" />
              <h3>{title}</h3>
              <p>{text}</p>
            </a>
          ))}
        </div>
      </section>

      <section className="home-section">
        <h2>Discovery guide</h2>
        <div className="guide-list">
          <details>
            <summary><Icon name="book" /> What does discovery collect?<Icon name="chevron" /></summary>
            <p>Discovery reads the model, serial number, software version, interfaces, IP addresses, VRFs and LLDP neighbours from each device. It normalizes the results across vendors, then creates or updates records in your source of truth. Device access is read-only. Manually curated fields are preserved, and cable creation is optional.</p>
          </details>
          <details>
            <summary><Icon name="network" /> Which inventories can I use?<Icon name="chevron" /></summary>
            <p>Use your YAML inventory (the default), a CSV file, NetBox, Infrahub or SQLite. For one device, enter its name, IP address and platform.</p>
            <p>For a CSV, match the name, management IP and platform columns. Each row needs a valid address such as <code>10.0.0.1</code> or <code>10.0.0.1/24</code>. For NetBox, filter by site, location, platform or device name. Devices need a primary IP to be included.</p>
            <p>Platforms include <code>ios</code>, <code>iosxr</code>, <code>nxos</code>, <code>eos</code>, <code>junos</code>, <code>srlinux</code>, <code>paloalto</code>, <code>f5</code> and <code>linux</code>. Driver names such as <code>cisco_iosxe</code> also work. Names are case-insensitive. The preview identifies unrecognized platforms.</p>
          </details>
          <details>
            <summary><Icon name="runs" /> How do I preview and follow a run?<Icon name="chevron" /></summary>
            <p>In <a href="#/run">New run</a>, choose your source and destination. Select <strong>Preview devices</strong> to read just the inventory. Check the addresses and platforms, then deselect any devices you want to leave out.</p>
            <p>Select <strong>Start discovery</strong> to follow progress per device. Other devices continue if one fails. Open <a href="#/runs">Runs</a> to review results, export a log or JSON report, or delete an old run.</p>
          </details>
        </div>
      </section>
    </>
  )
}

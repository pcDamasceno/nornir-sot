# nornir-sot

[![CI](https://github.com/pcDamasceno/nornir-sot/actions/workflows/ci.yml/badge.svg)](https://github.com/pcDamasceno/nornir-sot/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://github.com/pcDamasceno/nornir-sot/blob/main/LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)

**Discover your network with [Nornir] and sync it into your source of truth.**

nornir-sot logs into your devices over SSH, collects facts (inventory,
interfaces, IP addresses, VRFs, LLDP neighbours), normalizes them into a
vendor-neutral model, and writes them to [NetBox] or [Infrahub]. That covers
sites, devices, device types, interfaces, IPs, VRFs and, optionally, cables.
Devices are processed in parallel. Every run ends with a per-device report and
an exit code you can use in CI.

```text
validate ─▶ collect ─▶ process ─▶ sync ─▶ report
            (NAPALM,    (normalize   (NetBox,
             Scrapli,    to one       Infrahub,
             Netmiko,    model)       your sink)
             plugins)
```

## Features

- **Multi-vendor out of the box**: Cisco IOS/IOS-XE, IOS-XR and NX-OS,
  Arista EOS, Juniper Junos, Nokia SR Linux, Palo Alto PAN-OS, F5 BIG-IP and
  Linux.
- **Pick your transport**: NAPALM, Scrapli (Genie/TextFSM parsing) or
  Netmiko. Set it per run, per group or per host.
- **Pluggable at both ends**: add a vendor with a *collector* plugin, or a new
  target with a *sink* plugin. Both are written against a Pydantic contract and
  installed with `pip`, so you don't need to fork this project. See
  [docs/plugins.md](https://github.com/pcDamasceno/nornir-sot/blob/main/docs/plugins.md).
- **Safe by default on re-runs**: it is idempotent, never overwrites
  hand-curated fields, and only creates cables when you ask
  (`--create-cables`).
- **Any inventory source to any sink**: read the device list from the YAML
  inventory, NetBox, Infrahub, a CSV file or a SQLite database (`--from`),
  discover the live network, and write to NetBox or Infrahub (`--to`). See
  [Inventory sources](#inventory-sources).
- **Re-discovery from NetBox**: `--from netbox`, filter by site, location,
  platform or device. You can also write into a [netbox-branching] branch to
  review changes before merging.
- **Onboard one device ad hoc**: `--device-name/--device-ip/--device-platform`,
  with no inventory edit. This is handy when triggered from a CI pipeline.
- **Web UI**: configure a run, preview the devices it selects, watch it per
  host, review past runs and manage secrets from a browser. See
  [Web UI](#web-ui).
- **Reachability tracking**: devices that stop answering are flagged `failed`
  and recover to `active` on the next successful run.

## Installation

Requires Python ≥ 3.10, SSH reachability to your devices' management IPs, and
a NetBox API token with write permission (or an Infrahub one).

### From PyPI

```bash
pip install nornir-sot             # extras as below, e.g. "nornir-sot[web,infrahub]"
```

Or with [uv](https://docs.astral.sh/uv/):

```bash
uv tool install nornir-sot                    # puts nornir-sot on your PATH
uv tool install "nornir-sot[web,infrahub]"    # with extras
uvx nornir-sot --help                         # or run it once without installing
```

Inside a uv project, add it as a dependency instead: `uv add nornir-sot`.

`nornir-sot` reads `config.yaml`, `settings.yaml` and `inventory/` from the
current directory. Start from the samples in [`nornir_sot/`](https://github.com/pcDamasceno/nornir-sot/tree/main/nornir_sot).

### From source

```bash
git clone https://github.com/pcDamasceno/nornir-sot.git
cd nornir-sot
uv sync                      # or, without uv, see "With pip" below
uv sync --extra infrahub     # optional: the Infrahub sink
uv sync --extra aruba --extra huawei   # optional: HPE Aruba CX and Huawei NAPALM drivers
uv sync --extra genie        # optional: Genie parsers for the Scrapli collector (not on Windows)
```

### With pip

If you don't have [uv](https://docs.astral.sh/uv/), use pip in a virtual
environment. It installs the same package; only `uv.lock`'s pinned versions are
not used, so pip picks the newest ones `pyproject.toml` allows.

```bash
git clone https://github.com/pcDamasceno/nornir-sot.git
cd nornir-sot
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python -m pip install --upgrade pip
pip install -e .
```

Optional parts are extras, named in square brackets. Quote them, as some shells
read the brackets otherwise:

```bash
pip install -e ".[web]"              # the web UI
pip install -e ".[infrahub]"         # the Infrahub sink
pip install -e ".[aruba,huawei]"     # HPE Aruba CX and Huawei NAPALM drivers
pip install -e ".[panos]"            # NAPALM's PAN-OS driver
pip install -e ".[web,infrahub]"     # several at once
```

Activate the environment in every new terminal (`source .venv/bin/activate`)
before running `nornir-sot` or `nornir-sot-web`. Where this README says
`uv run <command>`, run just `<command>`.

### Docker

A published image, with your own files mounted:

```bash
docker pull ghcr.io/pcdamasceno/nornir-sot:latest
docker run --rm --env-file .env \
  -v "$PWD/settings.yaml:/app/nornir_sot/settings.yaml:ro" \
  -v "$PWD/config.yaml:/app/nornir_sot/config.yaml:ro" \
  -v "$PWD/inventory:/app/nornir_sot/inventory:ro" \
  ghcr.io/pcdamasceno/nornir-sot --hosts r1
```

Or build it from a checkout with Docker Compose. You don't need Python or uv on the host. The container uses your
`nornir_sot/.env`, `settings.yaml`, `config.yaml` and `inventory/`, so you can
edit them without rebuilding. Run logs are written to `nornir_sot/logs/`.

```bash
cp nornir_sot/.env.example nornir_sot/.env   # fill in NETBOX_TOKEN, DEVICE_*
docker compose build

# Same flags as the CLI. For example, this is the Docker form of
# `nornir-sot --from netbox --filter-site lab`:
docker compose run --rm nornir-sot --from netbox --filter-site lab
```

No NetBox to test against? Start a throwaway one at
http://localhost:8000 (login `admin`/`admin`). Set `NETBOX_PORT=8001` if port
8000 is already in use.

```bash
docker compose --profile netbox up -d netbox   # first boot takes ~2 min
```

Then point `nornir_sot/.env` at it with `NETBOX_URL=http://netbox:8080` and
`NETBOX_TOKEN=0123456789abcdef0123456789abcdef01234567`.

The container must be able to reach your devices over SSH. If they're on a
containerlab management network, add `network_mode: host` to the `nornir-sot`
service in `docker-compose.yml`.

The same image serves the [web UI](#with-docker).

## Quick start

Configuration lives in `nornir_sot/`. Run from that directory: `config.yaml`,
`settings.yaml` and `inventory/` are resolved relative to it.

```bash
cd nornir_sot

# 1. Credentials: environment variables, or a git-ignored .env file
cp .env.example .env         # then fill in NETBOX_URL, NETBOX_TOKEN, DEVICE_*

# 2. Describe your devices in inventory/hosts.yaml (Nornir SimpleInventory)
#    and review settings.yaml (site, tenant, interface filters, device types…)

# 3. Run
nornir-sot                                   # everything in the inventory
nornir-sot --hosts r1 r2 --collector scrapli # a subset, with another backend
nornir-sot --list-plugins                    # what's installed
```

More ways to run it:

```bash
# Onboard one new device without touching the inventory
nornir-sot --device-name r9 --device-ip 192.0.2.19 \
    --device-platform ios --site-name lab --device-role core-router

# Re-discover devices already in NetBox, into a review branch
nornir-sot --filter-site emea --netbox-branch rediscovery

# Write to Infrahub instead of NetBox
nornir-sot --to infrahub

# Devices listed in Infrahub, discovered and written to NetBox (and vice versa)
nornir-sot --from infrahub --to netbox
nornir-sot --from netbox --to infrahub
```

### Inventory sources

`--from` picks where the device list comes from; `--to` (alias `--sink`) picks
where the discovered data goes. A source only has to give each device a
**name**, a management **IP** and a **platform**. The platform names the
`inventory/groups.yaml` group (`ios`, `eos`, `srlinux`…) the device joins, and
that group supplies its credentials, connection options and collector.

| `--from` | Reads | Scope it with |
|---|---|---|
| `yaml` (default) | `inventory/hosts.yaml` | `--hosts` |
| `netbox` | NetBox devices, at their primary IP | `--filter-site/-location/-platform/-device` |
| `infrahub` | Infrahub nodes (`INFRAHUB_*` settings) | `--hosts` |
| `csv` | `--from-path devices.csv` | `--hosts` |
| `database` | `--from-path inventory.db` (SQLite) | `--hosts` |

```bash
nornir-sot --from csv --from-path devices.csv --to infrahub
nornir-sot --from database --from-path inventory.db --hosts r1 r2
```

A CSV needs a header row; by default the columns are `name,ip,platform`:

```csv
name,ip,platform
r1,192.0.2.1,ios
leaf1,192.0.2.11/24,eos
```

When your data uses other names, map them in `settings.yaml` (all optional):

```yaml
# CSV / database: field -> your column name
inventory_columns: {name: hostname, ip: mgmt_ip, platform: os}
# database: the query to run (default shown)
database_query: "SELECT name, ip, platform FROM devices"
# infrahub: the node kind and dotted paths through its relationships (defaults shown)
infrahub_inventory:
  kind: DcimDevice
  name: name
  ip: primary_address.address
  platform: platform.name
# any source: platform value -> inventory group, when they differ. Not needed for the
# names in "Supported platforms" (cisco_iosxe -> ios, juniper_junos -> junos, vrp -> huawei)
platform_map: {cisco-ios-xe: ios, "Arista EOS": eos}
```

Devices with no IP, a platform that matches no group, or a repeated name are
skipped with a warning. `--from-netbox` still works as the old spelling of
`--from netbox`.

`nornir-sot` is the installed console script. `python discovery.py` does the
same thing.

### Devices behind a jump host

nornir-sot has no proxy setting of its own: the SSH drivers read an OpenSSH
config file, so a jump host goes in there. Point each driver at it in the
group's connection options in `inventory/groups.yaml` (use an absolute path):

```yaml
ios:
  platform: ios
  connection_options:
    napalm:
      platform: ios
      extras:
        optional_args:
          ssh_config_file: /path/to/ssh_config
    netmiko:
      platform: cisco_ios
      extras:
        ssh_config_file: /path/to/ssh_config
    scrapli:
      platform: cisco_iosxe
      extras:
        auth_strict_key: false
        transport: system
        ssh_config_file: /path/to/ssh_config
```

Then send the devices through the jump host in that `ssh_config`:

```text
Host 10.1.1.* r1 r2
  ProxyJump admin@jump.example.com
```

`ProxyJump` needs the jump host to allow TCP forwarding. When it refuses
(`administratively prohibited: open failed`), relay with `nc` on the jump host
instead:

```text
Host 10.1.1.* r1 r2
  ProxyCommand ssh admin@jump.example.com nc %h %p
```

Notes:

- The jump-host login can't answer a password prompt, so use an SSH key
  there. In a lab, `sshpass -p <password> ssh ...` at the start of the
  `ProxyCommand` works too.
- A host's `hostname` can be a name only the jump host resolves. Because
  nornir-sot can't resolve it locally, it logs a warning and can't use that
  name's IP to help pick the primary IP. The run continues.
- Only SSH goes through the jump host. Drivers that use HTTPS, such as NAPALM
  `eos` (eAPI), don't read `ssh_config`. For those, open an SSH tunnel or
  SOCKS proxy yourself, or collect that platform with `--collector scrapli` or
  `netmiko`.

## Web UI

A browser page over the same command line: every CLI option as a form field
with its help text, a preview of the devices a run selects, one progress bar
per host while it runs, a record of past runs to review and export, and the
secrets a run needs.

From the repository root, build the frontend once (requires Node):

```bash
npm --prefix frontend ci && npm --prefix frontend run build
```

Start the server from the directory containing `settings.yaml`. With uv,
this also installs the web extra and finds the command in the project's virtual environment.

```bash
cd nornir_sot
uv run --extra web nornir-sot-web
```

With pip, activate the project's virtual environment and run `python -m pip install -e ".[web]"`
from the repository root. Then run `cd nornir_sot` and `nornir-sot-web` in that terminal.

It prints a URL such as `http://127.0.0.1:8765/?token=...`. Open it in a
browser on the same machine.

| Page | What it does |
|---|---|
| **Start here** | The first page: what a run does, what to fill in before the first one (secrets, settings, where the devices come from) and how to run it. |
| **New run** | Three steps. 1: pick where the devices come from (YAML, NetBox, Infrahub, CSV, SQLite or one new device) and fill in only that source's filters. 2: pick the destination and its options; *Check connection* logs in and checks the branch (and, for Infrahub, the mapping against your schema) without touching a device. 3: optional settings (collector, operations, logging). *Preview devices* lists what the run selects before anything connects; untick a device to leave it out. |
| **Runs** | Every run started from the page. Open one to follow it live or review it later: result per device, the log, *Export log* and *Export report (JSON)*. |
| **Settings** | `settings.yaml` as text, comments included. Checked as valid YAML before it is saved. |
| **Secrets** | Choose the secret engine (`.env` file or HashiCorp Vault KV v2), then set the NetBox/Infrahub tokens, the default device credentials and credentials per inventory group. Stored values are never sent back to the browser. |

### With Docker

The image already holds the built page, so Node is not needed on the host.

```bash
cp nornir_sot/.env.example nornir_sot/.env   # must exist before it is mounted
docker compose build
docker compose --profile web up web          # prints the URL with its token
```

The command line stays the image's default, so `docker compose run --rm
nornir-sot ...` works as before. `settings.yaml` and `.env` are mounted
writable, so what the page saves lands in your checkout.

### Things to know

- **It is a tool for one person on their own machine.** The server answers on
  `127.0.0.1` only (in Docker, the port is published on the host's
  `127.0.0.1`), and every call needs the token from the printed URL. There are
  no user accounts. From another machine, forward the port:
  `ssh -L 8765:127.0.0.1:8765 <host>`.
- **The token changes every time the server starts.** After a restart, open the
  new URL; with Docker, find it with `docker compose logs web`.
- **`nornir_sot/.env` must exist before `docker compose up`.** If it does not,
  Docker creates a directory with that name and the page cannot save secrets.
- **`WEB_PORT=9000 docker compose --profile web up web` changes the published
  port**, but the printed URL still says 8765: use your port.
- **Files the container writes under `nornir_sot/logs/` belong to root.**
- **With the Vault engine, the vault's own token is kept in `.env`**
  (`VAULT_TOKEN`); only the other secrets move to the vault. The command line
  reads the same engine. See
  [Secret engines](https://github.com/pcDamasceno/nornir-sot/blob/main/docs/running-nornir.md#secret-engines).
- **A run started from the page is recorded under `nornir_sot/logs/ui_runs/`**
  and stays there until you delete it.

## Running on a schedule

There is no built-in scheduler. A run is a command line plus `settings.yaml`,
`config.yaml`, `inventory/` and `nornir_sot/.env`, so cron, a systemd timer or
any other scheduler can start it. To get the options, set up a run in the web UI. The
**Runs** page lists its command line, and its *Run on a schedule* section
fills them into the examples below. Replace `/path/to/nornir-sot` with your checkout.

**cron, command line** (`crontab -e`, every day at 02:00):

```cron
0 2 * * * cd /path/to/nornir-sot/nornir_sot && /path/to/nornir-sot/.venv/bin/nornir-sot --from netbox --filter-site lab >> logs/cron.log 2>&1
```

**cron, Docker** (`-T` because cron has no terminal):

```cron
0 2 * * * cd /path/to/nornir-sot && docker compose run --rm -T nornir-sot --from netbox --filter-site lab >> nornir_sot/logs/cron.log 2>&1
```

**systemd timer**:

```ini
# /etc/systemd/system/nornir-sot.service
[Service]
Type=oneshot
WorkingDirectory=/path/to/nornir-sot/nornir_sot
ExecStart=/path/to/nornir-sot/.venv/bin/nornir-sot --from netbox --filter-site lab

# /etc/systemd/system/nornir-sot.timer
[Timer]
OnCalendar=*-*-* 02:00
Persistent=true

[Install]
WantedBy=timers.target
```

Enable it with `sudo systemctl enable --now nornir-sot.timer`. Its output goes to
`journalctl -u nornir-sot`.

Things to know:

- **Escape `%`.** In a crontab, write `\%`. In a systemd unit, write `%%`.
- **Credentials come from `nornir_sot/.env`** or the secret engine, the same as an
  interactive run, so there's nothing extra to export.
- **Scheduled runs don't show up on the Runs page.** Their output goes wherever you redirect it (`logs/cron.log` above). Add `--log-file` to also write a log file of its own.
- **A file picked in the web UI, such as a CSV, must still exist** at the path in
  the command.

## Supported platforms

| Platform | Inventory group | Also accepted as `platform` | Collectors |
|---|---|---|---|
| Cisco IOS / IOS-XE | `ios` | `cisco_iosxe`, `cisco_ios` | napalm, scrapli, netmiko |
| Cisco IOS-XR | `iosxr` | `cisco_iosxr`, `cisco_xr` | napalm (falls back to scrapli), scrapli, netmiko |
| Cisco NX-OS | `nxos` | `nxos_ssh`, `cisco_nxos` | napalm, scrapli, netmiko |
| Arista EOS | `eos` | `arista_eos` | napalm, scrapli, netmiko |
| Juniper Junos (MX, EX, QFX, SRX) | `junos` | `juniper_junos` | napalm, see [Juniper Junos](#juniper-junos) |
| HPE Aruba CX | `aoscx` | `aruba_aoscx` | napalm (`--extra aruba`) |
| Huawei CloudEngine / VRP | `huawei` | `vrp`, `huawei_vrp`, `ce` | napalm (`--extra huawei`) |
| Nokia SR Linux | `srlinux` | `nokia_srl` | netmiko |
| Palo Alto PAN-OS | `paloalto` | `panos`, `paloalto_panos` | paloalto (napalm with `--extra panos`) |
| F5 BIG-IP | `f5` | `f5_tmsh` | f5 |
| Fortinet FortiGate | `fortigate` | `fortinet`, `fortios` | fortigate (facts, interfaces, firewall rules; no LLDP, MACs or VDOMs) |
| Linux | `linux` | | netmiko |

A source's platform is matched to a group regardless of case, with spaces, dots
and hyphens read as `_`. Common slugs and display names are known too, such as
`cisco-ios-xe`, `Cisco NX-OS`, `PAN-OS`, `F5 BIG-IP` and `Aruba AOS-CX` (the
full list is `PLATFORM_ALIASES` in
[`discovery.py`](https://github.com/pcDamasceno/nornir-sot/blob/main/nornir_sot/discovery.py)). Anything else
can be mapped with `platform_map` in `settings.yaml` (see
[Inventory sources](#inventory-sources)).

### Juniper Junos

Collected by NAPALM's built-in `junos` driver, which needs nothing extra
installed. It talks **NETCONF over SSH**, so enable it on each device:

```text
set system services netconf ssh
commit
```

The driver connects on port 22. When NETCONF listens on 830 instead, set the
port on the group's NAPALM connection, next to its platform, in
`inventory/groups.yaml` (not under `extras`):

```yaml
junos:
  platform: junos
  connection_options:
    napalm:
      platform: junos
      port: 830
```

A device is a Junos one when its platform is `junos` or `juniper_junos`, from
any source. In a CSV:

```csv
name,ip,platform
mx1,192.0.2.21,junos
ex1,192.0.2.22,juniper_junos
```

Its own credentials, when they differ from the other devices', go in
`DEVICE_USERNAME_JUNOS` / `DEVICE_PASSWORD_JUNOS` (or the web UI's *Secrets*
page).

What is synced:

- **Interfaces** keep the device's names (`ge-0/0/0`, `xe-0/0/1`, `ae0`,
  `irb.10`, `lo0.0`), including the logical units, which is where Junos puts
  its IPs. `ge-` is typed 1000BASE-T, `xe-` 10G, `ae` a LAG, and units and
  tunnels (`gr-`, `lt-`, `st0`) virtual. `et-` ports are typed *other*, as the
  name does not say whether they are 40, 100 or 400G.
- **Management**: `fxp0`, `em0`, `me0` and `vme` count as management
  interfaces when the device's primary IP is chosen.
- **Never synced**: Junos's internal interfaces (`lsi`, `dsc`, `cbp0`, `pfe-…`,
  `pfh-…`, `jsrv`, `tap`, the `lo0.16384`/`lo0.16385` units, …) and their IPs.
  To leave out more, add a pattern to `interface_filters.exclude_patterns` in
  `settings.yaml`.
- **VRFs** come from the routing instances, and **LLDP** neighbours are read
  as for the other NAPALM platforms.

Need something else? A collector plugin is a single class; see
[examples/nornir-sot-mikrotik](https://github.com/pcDamasceno/nornir-sot/tree/main/examples/nornir-sot-mikrotik) for a complete,
installable MikroTik collector.

## Documentation

| Guide | |
|---|---|
| [Running the import](https://github.com/pcDamasceno/nornir-sot/blob/main/docs/running-nornir.md) | CLI flags, environment variables, operations, secret engines, web UI, output |
| [Reference](https://github.com/pcDamasceno/nornir-sot/blob/main/nornir_sot/README.md) | Collectors, re-discovery and branching, cables, device types, primary IP selection, config precedence |
| [Writing a plugin](https://github.com/pcDamasceno/nornir-sot/blob/main/docs/plugins.md) | Add a vendor (collector) or a source of truth (sink) |
| [Infrahub](https://github.com/pcDamasceno/nornir-sot/blob/main/docs/infrahub.md) | The Infrahub sink and its YAML schema mapping |
| [GitLab CI](https://github.com/pcDamasceno/nornir-sot/blob/main/docs/gitlab-ci.md) | Example pipeline to onboard devices on demand |

**For AI coding agents**: the package ships an agent skill
([`nornir_sot/.agents/skills/nornir-sot/SKILL.md`](https://github.com/pcDamasceno/nornir-sot/blob/main/nornir_sot/.agents/skills/nornir-sot/SKILL.md))
following [Library Skills](https://library-skills.io/). In a project that
depends on nornir-sot, run `uvx library-skills` (add `--claude` for Claude
Code) to link it, and nornir's own skills, into `.agents/skills/`.

## Repository layout

```text
nornir_sot/          The application (run from here)
  discovery.py       CLI entry point / orchestrator
  operations.py      Collection, one Nornir Operation per section
  secret_engines.py  Where secrets are kept (.env, Vault)
  web/               The web UI's API (FastAPI); serves the built page
  push_config.py     Push NetBox-rendered configs to devices
  settings.yaml      Discovery settings (overridable via env/CLI)
  config.yaml        Nornir runner configuration
  inventory/         Example Nornir SimpleInventory
  schemas/           The plugin contract (Pydantic models)
  plugins/           Collector/Sink base classes and registry
  collectors/        Built-in collectors
  sinks/             Built-in sinks (netbox, infrahub)
  tasks/             validate → collect → process → sync → report
frontend/            The web UI's page (React, built into nornir_sot/web/static)
examples/            A third-party collector plugin, Infrahub mapping, GitLab CI
tests/               pytest suite
docs/                Guides
```

## Development

```bash
uv sync --extra dev --extra infrahub
uv run ruff check .
uv run pytest
```

With pip, in the activated virtual environment:

```bash
pip install -e ".[dev,infrahub]"
ruff check .
pytest
```

Contributions are welcome. See [CONTRIBUTING.md](https://github.com/pcDamasceno/nornir-sot/blob/main/CONTRIBUTING.md).

## License

[MIT](https://github.com/pcDamasceno/nornir-sot/blob/main/LICENSE)

[Nornir]: https://github.com/nornir-automation/nornir
[NetBox]: https://netbox.dev
[Infrahub]: https://github.com/opsmill/infrahub
[netbox-branching]: https://github.com/netboxlabs/netbox-branching

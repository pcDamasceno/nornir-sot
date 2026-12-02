# Running the Nornir import

`nornir_sot/discovery.py` runs the discovery pipeline: **validate →
collect (NAPALM, Scrapli or Netmiko) → process → sync to NetBox → report**.
It runs hosts in parallel (50 workers by default, see `config.yaml`).

All commands below run from the `nornir_sot/` directory.

## Full inventory run

Devices are defined in `inventory/hosts.yaml` and grouped by platform in
`inventory/groups.yaml` (ios / eos / iosxr / nxos):

```bash
python discovery.py                      # everything in hosts.yaml
python discovery.py --hosts r2 r3        # subset
python discovery.py --collector scrapli  # use Scrapli instead of NAPALM
python discovery.py --debug --save-raw   # verbose + keep raw collected data
```

## Import a single new device (no inventory edit)

```bash
python discovery.py \
  --device-name r9 \
  --device-ip 172.20.20.19 \
  --device-platform ios \        # ios | eos | iosxr | nxos
  --site-name lab \              # optional NetBox site
  --device-role core-router      # optional NetBox device role
```

The device is injected into the inventory at runtime, inherits connection
options from the platform group, and the run is limited to just that device.
Site and role are created in NetBox if they don't exist.

## Configuration

Precedence: **CLI flags → environment variables → `settings.yaml`**.

| Environment variable    | settings.yaml key       | CLI flag        |
|-------------------------|-------------------------|-----------------|
| `NETBOX_URL`            | `netbox_url`            | —               |
| `NETBOX_TOKEN`          | `netbox_token`          | —               |
| `NETBOX_VALIDATE_CERTS` | `netbox_validate_certs` | —               |
| `SITE_NAME`             | `site_name`             | `--site-name`   |
| `DEVICE_ROLE`           | `device_role`           | `--device-role` |
| `TENANT`                | `tenant`                | —               |
| `RAW_DATA_PATH`         | `raw_data_path`         | —               |
| `CREATE_CABLES`         | `create_cables`         | `--create-cables` |
| `UPDATE_EXISTING`       | `update_existing`       | `--no-update-existing` |
| `SAVE_RAW_DATA`         | `save_raw_data`         | `--save-raw`    |
| `DEBUG`                 | `debug`                 | `--debug`       |
| —                       | `operations`            | `--operations`  |
| `DEVICE_USERNAME`       | — (inventory defaults)  | —               |
| `DEVICE_PASSWORD`       | — (inventory defaults)  | —               |

`settings.yaml` additionally controls interface exclusion patterns, the
model-string → NetBox device-type mapping, LLDP cable defaults, and
collection retries.

Collection is split into **operations** -- `facts`, `interfaces`,
`interfaces_ip`, `neighbors`, `vrfs`, `vlans`, `firewall_policies` -- each implemented per platform and
collector. `facts` and `interfaces` always run; the rest can be chosen per run
(`--operations interfaces_ip vrfs`), in `settings.yaml` (`operations:`), or per
inventory group (`data: operations: [...]`). Left unset, a run collects what it
needs: `vrfs` unless `sync_vrfs` is false, `neighbors` only with
`create_cables` or a sink other than NetBox. `vlans` and `firewall_policies`
are opt-in. `vlans` comes from NAPALM's `get_vlans` (the ios, nxos, nxos_ssh,
eos and junos drivers). `firewall_policies` is read on Palo Alto
(`show running security-policy`, the security rulebase) and from NAPALM's
`get_firewall_policies` where a driver has it (none of the installed ones do);
elsewhere it is logged and skipped. No sink writes them yet; they land in the
collected payload. A failing optional operation is logged and skipped, and named
in the host report, the summary and the JSON report (`timed out: ...` for a
timeout), while the device is still synced; a failing required one fails that
device and names the operation. With `--debug`, each operation's duration is logged.

Cable creation is **off by default** — see `create_cables` in the
[Nornir README](../nornir_sot/README.md).

## Output

- On a terminal, one progress bar per device being worked on -- one per busy
  worker thread -- showing the step it is on (each operation, then process,
  then sync), above a bar for the whole run
- With `--json-progress`, the same events as one JSON object per line on stdout
- A `Progress 12/40: [R1] done` log line as each device finishes
- How long the run took and its 5 slowest devices, logged at the end
- Console summary per host and for the whole run
- With `--save-raw` / `SAVE_RAW_DATA=true`: raw getter output and a JSON
  report per device under `RAW_DATA_PATH` (default `/tmp/netbox_discovery`)
- Exit code is non-zero if any host failed — usable in CI

## Secret engines

Secrets are environment variables (`NETBOX_TOKEN`, `DEVICE_PASSWORD`,
`DEVICE_PASSWORD_<GROUP>`, ...). Where they are kept is the secret engine:

| `SECRET_ENGINE` | Kept in |
|---|---|
| `env` (default) | `nornir_sot/.env` |
| `vault` | one HashiCorp Vault KV v2 secret, a field per variable: `VAULT_ADDR`, `VAULT_TOKEN`, `VAULT_MOUNT` (default `secret`), `VAULT_PATH` (default `nornir-sot`) |

The selection and the engine's own settings live in `.env` or the environment.
A run reads `.env`, then the engine; a variable that is already set is never
replaced, so the real environment wins over `.env`, and `.env` over the vault.
Adding an engine is one class in `secret_engines.py`.

## Web UI

From the repository root:

```bash
npm --prefix frontend ci && npm --prefix frontend run build   # once
cd nornir_sot
uv run --extra web nornir-sot-web
```

A React page over a FastAPI server that drives the same command line:

- **New run**: every CLI option as a form field with its help text (the form
  is the argument parser, so it never lags behind). *Preview devices* lists
  what the options select -- `--from`, filters and all -- before anything
  connects; untick devices to leave them out.
- **Runs**: each run is recorded under `logs/ui_runs/`. Open one to follow it
  live (a bar per host being worked on, threads running) or to review it
  later: result per device, the log, and *Export log* / *Export report*.
- **Settings**: `settings.yaml` as text, comments included; checked before it
  is saved.
- **Secrets**: choose the secret engine, then set the source-of-truth tokens,
  the default device credentials and credentials per inventory group. Stored
  values are never sent back to the browser.

It listens on 127.0.0.1 only and every call needs the token from the printed
URL: it is a tool for one person, not a shared service. To reach it from
another machine, forward the port: `ssh -L 8765:127.0.0.1:8765 <host>`.

With Docker, the image already holds the built page:

```bash
cp nornir_sot/.env.example nornir_sot/.env     # must exist before it is mounted
docker compose --profile web up web            # prints the URL with its token
```

The port is published on the Docker host's 127.0.0.1 only. `settings.yaml` and
`.env` are mounted writable, so what the page saves lands in your checkout.

Working on the page: `npm --prefix frontend run dev` serves it with hot reload
and forwards `/api` to a running `nornir-sot-web`.

`--list-hosts` on the command line prints the same device preview as JSON.

## Troubleshooting

- **Collection failed / timeout** — check SSH reachability and credentials
  (`DEVICE_USERNAME`/`DEVICE_PASSWORD` or `inventory/defaults.yaml`); IOS
  devices use the paramiko transport (see `inventory/groups.yaml`).
- **Cannot reach NetBox API** — the pre-flight validation tests
  `NETBOX_URL/api/` before touching any device.
- **Unknown platform group** — `--device-platform` must be one of the groups
  defined in `inventory/groups.yaml`.

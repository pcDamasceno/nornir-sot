# Running the Nornir import

`nornir-sot` (`nornir_sot/discovery.py`) runs the discovery pipeline: **validate →
collect (NAPALM, Scrapli or Netmiko) → process → sync to NetBox → report**.
It runs hosts in parallel (50 workers by default, see `config.yaml`).

All commands below run from the `nornir_sot/` directory.

## Full inventory run

Devices are defined in `inventory/hosts.yaml` and grouped by platform in
`inventory/groups.yaml`:

```bash
nornir-sot                      # everything in hosts.yaml
nornir-sot --hosts r2 r3        # subset
nornir-sot --collector scrapli  # use Scrapli instead of NAPALM
nornir-sot --debug --save-raw   # verbose + keep raw collected data
```

## Import a single new device (no inventory edit)

See [Importing a single new device](../nornir_sot/README.md#importing-a-single-new-device-no-inventory-edit-needed).

## Configuration

Precedence: **CLI flags → environment variables → `settings.yaml`**. The full
table is in [Configuration precedence](../nornir_sot/README.md#configuration-precedence).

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

See [Web UI](../README.md#web-ui) for how to start it and what each page does.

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

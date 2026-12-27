---
name: nornir-sot
description: Run, configure and extend nornir-sot, which discovers network devices over SSH with Nornir (NAPALM, Scrapli, Netmiko) and syncs them into NetBox or Infrahub. Use when running nornir-sot, editing its config.yaml, settings.yaml or inventory, picking an inventory source or sink, debugging a failed discovery run, or writing a collector or sink plugin.
---

# nornir-sot

nornir-sot logs into devices, collects facts, interfaces, IPs, VRFs and LLDP
neighbours, normalizes them into one model and writes them to NetBox or
Infrahub. A run goes: validate, collect, process, sync, report.

## Before running

- `nornir-sot` reads `config.yaml`, `settings.yaml` and `inventory/`
  (`hosts.yaml`, `groups.yaml`, `defaults.yaml`) from the **current
  directory**. Run it from the folder that holds them.
- Secrets come from environment variables or a git-ignored `.env` in that
  folder: `NETBOX_URL`, `NETBOX_TOKEN`, `DEVICE_USERNAME`, `DEVICE_PASSWORD`,
  per group `DEVICE_PASSWORD_<GROUP>`. `SECRET_ENGINE=vault` reads them from
  HashiCorp Vault (`VAULT_ADDR`, `VAULT_TOKEN`, `VAULT_MOUNT`, `VAULT_PATH`).
  Never write secrets into YAML files or commit `.env`.
- Precedence: CLI flags, then environment variables, then `settings.yaml`.

## Look before you write

A run writes to the source of truth. Check first, without touching anything:

```bash
nornir-sot --list-plugins   # installed collectors and sinks
nornir-sot --list-hosts     # JSON of the devices this run would select; connects to nothing
nornir-sot --check-sink     # opens the sink (auth, branch, Infrahub mapping); connects to no device.
                            # On NetBox it creates the custom fields settings enforce.
```

For a reviewable change in NetBox, write into a branch:
`--netbox-branch NAME` (netbox-branching) or `--infrahub-branch NAME`.

## Common runs

```bash
nornir-sot                                     # the whole inventory
nornir-sot --hosts r1 r2 --collector scrapli   # a subset, another backend
nornir-sot --device-name r9 --device-ip 192.0.2.19 \
    --device-platform ios --site-name lab --device-role core-router  # one device, no inventory edit
nornir-sot --from netbox --filter-site emea --netbox-branch rediscovery
nornir-sot --from csv --from-path devices.csv --to infrahub
nornir-sot --from database --from-path inventory.db --hosts r1 r2
nornir-sot -o report.json --log-file           # JSON report and a log file under logs/
```

- `--from` is `yaml` (default), `netbox`, `infrahub`, `csv` or `database`.
  A source only has to give each device a name, a management IP and a
  platform; the platform names the `inventory/groups.yaml` group that supplies
  credentials, connection options and collector. Map other column names with
  `inventory_columns` and other platform names with `platform_map` in
  `settings.yaml`.
- `--to` (alias `--sink`) is `netbox` (default), `infrahub` or a plugin.
- `--collector` is `napalm` (default), `scrapli`, `netmiko` or a plugin. It
  can also be set per group or host in the inventory.
- `--operations` picks from `facts`, `interfaces`, `interfaces_ip`,
  `neighbors`, `vrfs`, `vlans`, `firewall_policies`. `facts` and `interfaces`
  always run; `vlans` and `firewall_policies` are opt-in.
- Cables are created only with `--create-cables`. Re-runs are idempotent, but
  a device already in NetBox gets the fields named by `update_existing` in
  `settings.yaml` refreshed, and IPs it no longer has are **deleted**.
  `--no-update-existing` only adds.
- `--json-progress` prints one JSON event per line, for a program driving the
  run. The exit code is non-zero if any host failed, so it works in CI.
- `nornir-sot-web` (extra `web`) starts the browser UI. `nornir-sot-push`
  pushes NetBox-rendered config **to devices**: never run it without the
  user asking.

## When a run fails

- Collection failed or timed out: check SSH reachability and the credentials
  for that device's group; rerun the one host with `--hosts NAME --debug`.
- Cannot reach NetBox: the pre-flight check calls `NETBOX_URL/api/` before
  any device is touched; fix the URL or token first.
- Unknown platform group: the platform must match a group in
  `inventory/groups.yaml`, or be mapped with `platform_map`.
- `--save-raw` keeps the raw getter output per device under `RAW_DATA_PATH`
  (default `/tmp/netbox_discovery`) to see what the device returned.

## Plugins

A new vendor is a *collector*, a new target is a *sink*. Both are separate
packages written against the Pydantic contract in `nornir_sot.schemas`
(`DiscoveredDevice`, `DiscoveredInterface`, `DiscoveredIP`) and registered
with entry points, so nornir-sot is not forked. Read `docs/plugins.md` in the
repository (https://github.com/pcDamasceno/nornir-sot/blob/main/docs/plugins.md)
before writing one; `examples/nornir-sot-mikrotik` is a complete collector.
Check that it is picked up with `nornir-sot --list-plugins`.

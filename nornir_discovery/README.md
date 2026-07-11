# Nornir Discovery → NetBox

Nornir-based replacement for the `pb_to_netbox.yaml` Ansible playbook.
Collects facts from network devices (NAPALM, Scrapli or Netmiko) and syncs
sites, devices, interfaces, IPs and LLDP cables into NetBox.

## Quick start

Dependencies are declared in the repo-root `pyproject.toml` and locked in
`uv.lock`, installed with [uv](https://docs.astral.sh/uv/). Run `discovery.py`
from this directory — it resolves `config.yaml` and `inventory/` relative to
the cwd.

```bash
uv sync                                              # from the repo root
cd nornir_discovery
uv run python discovery.py                           # full inventory (inventory/hosts.yaml)
uv run python discovery.py --hosts pe-emea-01        # subset of the inventory
uv run python discovery.py --site-name lab --debug
```

## Collectors

| Backend   | Platforms             | Notes                                  |
|-----------|-----------------------|----------------------------------------|
| `napalm`  | ios, eos, iosxr, nxos | Default.                               |
| `scrapli` | ios, eos, iosxr, nxos | Parses with Genie, falls back to TextFSM. |
| `netmiko` | srlinux               | NAPALM ships no SR Linux driver.       |

A group pins its backend with `data.collector` in `inventory/groups.yaml` — the
`srlinux` group does, because nothing else can talk to it. Pinned groups ignore
`--collector`, so one run discovers a mixed-vendor inventory.

To support a new Netmiko platform, add a collector to the `_COLLECTORS` registry
in `tasks/collect_netmiko.py` that returns the same dict shape as
`collect_napalm()`, and a matching group in `inventory/groups.yaml`.

### What this cannot reach

Collection is SSH-only. The `intent-lab` containerlab topology also runs three
FRR routers and an Alpine OOB bridge, and none of those images ship an `sshd` —
there is no CLI to log into. Collecting them needs a different transport
(`docker exec` + `vtysh`, or gNMI), not another Netmiko platform.

## Importing a single new device (no inventory edit needed)

```bash
uv run python discovery.py \
  --device-name r9 \
  --device-ip 172.20.20.19 \
  --device-platform ios \      # ios | eos | iosxr | nxos | srlinux (inventory/groups.yaml)
  --site-name lab \            # optional: NetBox site (default: settings.yaml)
  --device-role core-router    # optional: NetBox device role (default: settings.yaml)
```

Site and role are created in NetBox if they don't exist yet.

The device is injected into the Nornir inventory at runtime, inherits
connection options from the chosen platform group, and the run is limited
to just that device.

## Configuration precedence

`CLI flags` → `environment variables` → `settings.yaml`

| Environment variable    | settings.yaml key      | Notes                        |
|-------------------------|------------------------|------------------------------|
| `NETBOX_URL`            | `netbox_url`           |                              |
| `NETBOX_TOKEN`          | `netbox_token`         | keep out of git — use env    |
| `NETBOX_VALIDATE_CERTS` | `netbox_validate_certs`| `true`/`false`               |
| `SITE_NAME`             | `site_name`            |                              |
| `TENANT`                | `tenant`               |                              |
| `DEVICE_ROLE`           | `device_role`          |                              |
| `RAW_DATA_PATH`         | `raw_data_path`        | report/raw-data output dir   |
| `LLDP_ENABLED`          | `lldp_enabled`         | `true`/`false`               |
| `SAVE_RAW_DATA`         | `save_raw_data`        | `true`/`false`               |
| `DEBUG`                 | `debug`                | `true`/`false`               |
| `DEVICE_USERNAME`       | —                      | overrides inventory defaults |
| `DEVICE_PASSWORD`       | —                      | overrides inventory defaults |

`DEVICE_USERNAME` / `DEVICE_PASSWORD` replace `inventory/defaults.yaml`, not
per-host credentials. A host that sets its own `username`/`password` keeps them,
which is how one run covers devices that don't share a password.

Settings without an environment override:

- `lldp_exclude_management` (default `true`) — LLDP heard on a management port
  comes from the shared OOB network, so it is not turned into a cable. Set it
  `false` only if your management ports are genuinely cabled point-to-point.

## Primary IP selection

The device's primary IPv4 in NetBox is chosen in order:

1. The first IPv4 found on a management interface (`Management*`, `mgmt*`,
   `ma0`, `fxp0`, `em0`, ...).
2. If the device has no management interface, the IP address used to log in
   (the inventory `hostname`), provided it was discovered on one of the
   device's interfaces.

## ACI and SD-WAN devices

Platforms whose name contains `aci` or `sdwan`/`sd-wan` report IP addresses
on interfaces the collector doesn't return. For those devices the sync does
not drop such addresses: it creates the missing interface on the fly and
imports the IPs with it.

## GitLab CI

`.gitlab-ci.yml` (repo root) runs this import in CI. To onboard a new
device, trigger a pipeline with variables:

```bash
curl -X POST \
  -F "token=$TRIGGER_TOKEN" \
  -F "ref=main" \
  -F "variables[DEVICE_NAME]=r9" \
  -F "variables[DEVICE_IP]=172.20.20.19" \
  -F "variables[DEVICE_PLATFORM]=ios" \
  -F "variables[SITE_NAME]=lab" \
  -F "variables[DEVICE_ROLE]=core-router" \
  "https://gitlab.example.com/api/v4/projects/<id>/trigger/pipeline"
```

Set `NETBOX_URL`, `NETBOX_TOKEN`, `DEVICE_USERNAME` and `DEVICE_PASSWORD`
as masked CI/CD variables (Settings → CI/CD → Variables). Discovery
reports are kept as pipeline artifacts. A manual `import:all-devices`
job on the default branch re-imports the whole static inventory.

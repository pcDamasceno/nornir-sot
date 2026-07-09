# Running the Nornir import

`nornir_discovery/discovery.py` is a Python port of the Ansible role with the
same pipeline: **validate → collect (NAPALM or Scrapli) → process → sync to
NetBox → report**. It runs hosts in parallel (10 workers by default, see
`config.yaml`).

All commands below run from the `nornir_discovery/` directory.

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
| `LLDP_ENABLED`          | `lldp_enabled`          | —               |
| `SAVE_RAW_DATA`         | `save_raw_data`         | `--save-raw`    |
| `DEBUG`                 | `debug`                 | `--debug`       |
| `DEVICE_USERNAME`       | — (inventory defaults)  | —               |
| `DEVICE_PASSWORD`       | — (inventory defaults)  | —               |

`settings.yaml` additionally controls interface exclusion patterns, the
model-string → NetBox device-type mapping, LLDP cable defaults, and
collection retries.

## Output

- Console summary per host and for the whole run
- With `--save-raw` / `SAVE_RAW_DATA=true`: raw getter output and a JSON
  report per device under `RAW_DATA_PATH` (default `/tmp/netbox_discovery`)
- Exit code is non-zero if any host failed — usable in CI

## Troubleshooting

- **Collection failed / timeout** — check SSH reachability and credentials
  (`DEVICE_USERNAME`/`DEVICE_PASSWORD` or `inventory/defaults.yaml`); IOS
  devices use the paramiko transport (see `inventory/groups.yaml`).
- **Cannot reach NetBox API** — the pre-flight validation tests
  `NETBOX_URL/api/` before touching any device.
- **Unknown platform group** — `--device-platform` must be one of the groups
  defined in `inventory/groups.yaml`.

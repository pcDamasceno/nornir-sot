# Nornir Discovery → NetBox

Nornir-based replacement for the `pb_to_netbox.yaml` Ansible playbook.
Collects facts from network devices (NAPALM or Scrapli) and syncs
sites, devices, interfaces, IPs and LLDP cables into NetBox.

## Quick start

Dependencies are declared in the repo-root `pyproject.toml` and installed
with [uv](https://docs.astral.sh/uv/). Run `discovery.py` from this
directory — it resolves `config.yaml` and `inventory/` relative to the cwd.

```bash
uv sync                                       # from the repo root
cd nornir_discovery
uv run python discovery.py                    # full inventory (inventory/hosts.yaml)
uv run python discovery.py --hosts r2 r3      # subset of the inventory
uv run python discovery.py --site-name lab --debug
```

## Importing a single new device (no inventory edit needed)

```bash
uv run python discovery.py \
  --device-name r9 \
  --device-ip 172.20.20.19 \
  --device-platform ios \      # ios | eos | iosxr | nxos (inventory/groups.yaml)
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

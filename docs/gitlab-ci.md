# GitLab CI

[`examples/gitlab-ci/.gitlab-ci.yml`](../examples/gitlab-ci/.gitlab-ci.yml) runs the
import from a GitLab pipeline. It is an example, not this repository's own CI
(that is GitHub Actions): copy it to the root of your fork or deployment repo
and adjust it there. The runner must be
able to reach both NetBox and the devices' management IPs — use a runner
inside your network, not a shared SaaS runner.

## One-time setup

Set these as **masked** CI/CD variables (Settings → CI/CD → Variables):

| Variable          | Purpose                        |
|-------------------|--------------------------------|
| `NETBOX_URL`      | NetBox base URL                |
| `NETBOX_TOKEN`    | NetBox API token (write)       |
| `DEVICE_USERNAME` | SSH username for devices       |
| `DEVICE_PASSWORD` | SSH password for devices       |

## Onboarding a new device

Run a pipeline (web UI → *Run pipeline*, a trigger token, or the API) with these
**inputs** (declared in the file's `spec:` header; CI/CD variables of the same
name are not read for this job):

| Input             | Required | Example       |
|-------------------|----------|---------------|
| `device_name`     | yes      | `r9`          |
| `device_ip`       | yes      | `192.0.2.19`  |
| `device_platform` | no (default `ios`) | a group in `inventory/groups.yaml`, from the `options:` list in `spec:` |
| `site_name`       | no       | `lab`         |
| `device_role`     | no       | `core-router` |
| `collector`       | no       | `napalm` \| `scrapli` \| `netmiko` |

API example:

```bash
curl -X POST \
  -F "token=$TRIGGER_TOKEN" \
  -F "ref=main" \
  -F "inputs[device_name]=r9" \
  -F "inputs[device_ip]=192.0.2.19" \
  -F "inputs[device_platform]=ios" \
  -F "inputs[site_name]=lab" \
  -F "inputs[device_role]=core-router" \
  "https://gitlab.example.com/api/v4/projects/<project-id>/trigger/pipeline"
```

(Create the trigger token under Settings → CI/CD → Pipeline trigger tokens.)

## Re-discovering devices already in NetBox

Set any of the `filter_site`, `filter_location`, `filter_platform` or
`filter_device` inputs (space-separated lists), or the `FILTER_*` CI/CD variables
of the same name, for example `-F "inputs[filter_site]=emea"`. `from_netbox=true`
with no filter re-discovers every device in NetBox. `netbox_branch` writes into a
netbox-branching branch instead of main.

## Jobs

| Job | When | What it does |
|-----|------|--------------|
| `lint` | every push / MR | byte-compiles `nornir_sot/`, validates all YAML, runs pytest and ruff, smoke-tests the CLI |
| `import:new-device` | `device_name` + `device_ip` inputs set | imports that one device |
| `rediscover:from-netbox` | any filter input / variable, or manual on the default branch | re-discovers NetBox devices (`--from netbox`) |
| `import:all-devices` | manual, default branch | re-imports the whole static inventory |

The import jobs upload the discovery reports (`discovery_output/`) as
artifacts, kept for one week, even when the job fails.

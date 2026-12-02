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

Run a pipeline (web UI → *Run pipeline*, a trigger token, or the API) with:

| Variable          | Required | Example       |
|-------------------|----------|---------------|
| `DEVICE_NAME`     | yes      | `r9`          |
| `DEVICE_IP`       | yes      | `172.20.20.19`|
| `DEVICE_PLATFORM` | no (default `ios`) | `ios` \| `eos` \| `iosxr` \| `nxos` |
| `SITE_NAME`       | no       | `lab`         |
| `DEVICE_ROLE`     | no       | `core-router` |
| `COLLECTOR`       | no       | `napalm` \| `scrapli` |

API example:

```bash
curl -X POST \
  -F "token=$TRIGGER_TOKEN" \
  -F "ref=main" \
  -F "variables[DEVICE_NAME]=r9" \
  -F "variables[DEVICE_IP]=172.20.20.19" \
  -F "variables[DEVICE_PLATFORM]=ios" \
  -F "variables[SITE_NAME]=lab" \
  -F "variables[DEVICE_ROLE]=core-router" \
  "https://gitlab.example.com/api/v4/projects/<project-id>/trigger/pipeline"
```

(Create the trigger token under Settings → CI/CD → Pipeline trigger tokens.)

## Jobs

| Job | When | What it does |
|-----|------|--------------|
| `lint` | every push / MR | byte-compiles `nornir_sot/`, validates all YAML, smoke-tests the CLI |
| `import:new-device` | pipeline has `DEVICE_NAME` + `DEVICE_IP` | imports that one device |
| `import:all-devices` | manual, default branch | re-imports the whole static inventory |

Both import jobs upload the discovery reports (`discovery_output/`) as
artifacts, kept for one week, even when the job fails.

# Installation

## Requirements

- Python ≥ 3.10
- Network reachability to your NetBox instance **and** to the devices'
  management IPs (SSH)
- A NetBox API token with write permissions

## Python dependencies

Dependencies are declared in `pyproject.toml` and locked in `uv.lock`. With
[uv](https://docs.astral.sh/uv/):

```bash
uv sync                     # add "--extra dev" for ruff + pytest
```

or with pip:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .            # add ".[dev]" for ruff + pytest
```

## Credentials

Never commit real credentials. Use environment variables, or put them in
the git-ignored `nornir_sot/.env`:

```bash
export NETBOX_URL="https://netbox.example.com"
export NETBOX_TOKEN="..."
export DEVICE_USERNAME="admin"       # SSH login for the devices
export DEVICE_PASSWORD="..."
```

`DEVICE_USERNAME` / `DEVICE_PASSWORD` replace the inventory defaults; `DEVICE_USERNAME_<GROUP>` / `DEVICE_PASSWORD_<GROUP>` (e.g. `DEVICE_PASSWORD_F5`)
set them for one inventory group. A host
that pins its own credentials in `inventory/hosts.yaml` keeps them.

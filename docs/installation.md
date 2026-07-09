# Installation

## Requirements

- Python ≥ 3.10
- Network reachability to your NetBox instance **and** to the devices'
  management IPs (SSH)
- A NetBox API token with write permissions

## Python dependencies (Nornir import + helper scripts)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r nornir_discovery/requirements.txt
```

or install the project (same dependencies, defined in `pyproject.toml`):

```bash
pip install -e .            # add ".[dev]" for ruff + pytest
```

## Ansible (only for the playbook-based import)

```bash
pip install ansible
ansible-galaxy collection install netbox.netbox napalm.napalm
pip install pynetbox napalm   # required by those collections
```

## Credentials

Never commit real credentials. The two engines read them differently:

**Nornir** — environment variables (recommended) or
`nornir_discovery/settings.yaml` / `inventory/defaults.yaml`:

```bash
export NETBOX_URL="https://netbox.example.com"
export NETBOX_TOKEN="..."
export DEVICE_USERNAME="admin"       # SSH login for the devices
export DEVICE_PASSWORD="..."
```

**Ansible** — an encrypted vault file at `inventory/group_vars/all/vault.yaml`
providing:

```yaml
vault_NETBOX_URL: "https://netbox.example.com"
vault_NETBOX_TOKEN: "..."
vault_ansible_user: "admin"
vault_ansible_password: "..."
```

Encrypt it and store the vault password where `ansible.cfg` expects it:

```bash
ansible-vault encrypt inventory/group_vars/all/vault.yaml
echo "my-vault-pass" > ~/.vault_pass.txt && chmod 600 ~/.vault_pass.txt
```

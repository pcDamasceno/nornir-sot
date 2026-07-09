# network_to_nb

Discover network devices (Cisco IOS/IOS-XR/NX-OS, Arista EOS, Juniper) and
populate [NetBox](https://netbox.dev) with sites, devices, interfaces, IP
addresses and LLDP-derived cables.

The same discovery pipeline is implemented twice — pick the engine that fits
your workflow:

| Engine | Entry point | Docs |
|--------|-------------|------|
| **Ansible** | `playbooks/pb_to_netbox.yaml` + role `autonetops_discovery_to_netbox` | [docs/running-ansible.md](docs/running-ansible.md) |
| **Nornir** (Python) | `nornir_discovery/discovery.py` | [docs/running-nornir.md](docs/running-nornir.md) |

The Nornir version also runs in CI: a GitLab pipeline can be triggered with a
device name/IP/platform (and optionally site and role) to onboard a single new
device — see [docs/gitlab-ci.md](docs/gitlab-ci.md).

## Quick start

```bash
# 1. Install (see docs/installation.md for details)
pip install -r nornir_discovery/requirements.txt   # or: pip install -e .

# 2. Point at your NetBox (or edit nornir_discovery/settings.yaml)
export NETBOX_URL="https://netbox.example.com"
export NETBOX_TOKEN="your-api-token"
export DEVICE_USERNAME="admin"
export DEVICE_PASSWORD="admin"

# 3a. Import everything in nornir_discovery/inventory/hosts.yaml
cd nornir_discovery && python discovery.py

# 3b. ...or import one new device without touching the inventory
python discovery.py --device-name r9 --device-ip 172.20.20.19 \
    --device-platform ios --site-name lab --device-role core-router
```

The Ansible equivalent:

```bash
ansible-galaxy collection install netbox.netbox napalm.napalm
ansible-playbook playbooks/pb_to_netbox.yaml -e site_name=prod
```

## Repository layout

```
├── playbooks/               Ansible playbooks (pb_to_netbox.yaml = main import)
├── roles/
│   └── autonetops_discovery_to_netbox/   Discovery role (collect → process → sync)
├── inventory/               Ansible inventory + group_vars (credentials via vault)
├── nornir_discovery/        Nornir/Python port of the role
│   ├── discovery.py         CLI entry point
│   ├── settings.yaml        Discovery settings (overridable via env/CLI)
│   └── inventory/           Nornir SimpleInventory (hosts/groups/defaults)
├── scripts/                 Standalone NetBox helper scripts (post-import cleanup)
├── docs/                    How-to documentation
├── .gitlab-ci.yml           CI pipeline: lint + on-demand device import
└── pyproject.toml           Python project metadata / dependencies
```

## Documentation

- [Installation](docs/installation.md) — Python deps, Ansible collections, vault setup
- [Running the Ansible import](docs/running-ansible.md)
- [Running the Nornir import](docs/running-nornir.md) — CLI flags, env vars, ad-hoc devices
- [GitLab CI](docs/gitlab-ci.md) — trigger the import from a pipeline

## Helper scripts

`scripts/` contains standalone post-import utilities (each supports
`--dry-run`; see [scripts/README.md](scripts/README.md)):

- `associate_unassigned_ips.py` — attach unassigned IPs to interfaces based on their description
- `set_primary_ips.py` — pick a primary IPv4 per device from its management interface
- `assign_site_by_name.py` — assign devices to sites inferred from the hostname
- `tag_bgp_by_ip.py` — tag devices that own IPs from a given list

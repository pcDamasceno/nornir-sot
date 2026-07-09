# Running the Ansible import

The playbook `playbooks/pb_to_netbox.yaml` runs the
`autonetops_discovery_to_netbox` role against every host in the inventory:
it collects facts via NAPALM, normalizes them, then creates the site,
device (+ manufacturer, device type, platform), interfaces, IP addresses
and LLDP cables in NetBox.

## 1. Inventory

Devices live in `inventory/inv.yaml`, grouped by platform:

```yaml
all:
  children:
    ios:
      hosts:
        r1:
          ansible_host: 172.20.20.11
```

Connection settings per platform group are in
`inventory/group_vars/<group>/conn.yaml` (network_cli + paramiko for IOS).
Credentials come from the vault — see [installation.md](installation.md).

## 2. Run

```bash
ansible-playbook playbooks/pb_to_netbox.yaml -e site_name=prod
```

Useful variations:

```bash
# Limit to specific devices
ansible-playbook playbooks/pb_to_netbox.yaml -e site_name=prod --limit r1,r2

# Run only part of the pipeline (tags: discovery, collect, process, cables, netbox)
ansible-playbook playbooks/pb_to_netbox.yaml -e site_name=prod --tags collect,process

# Verify connectivity first
ansible-playbook playbooks/test_netbox_connection.yaml
ansible-playbook playbooks/pb_get_napalm_info.yaml --limit r1
```

`site_name` is required — devices are created under that NetBox site.

## 3. Tuning

Role behavior is controlled by variables in
`roles/autonetops_discovery_to_netbox/defaults/main.yml` — e.g. which NAPALM
getters run (`netbox_discovery_napalm_facts`), whether each object type is
created (`netbox_discovery_create_*`), default device role/status, and cable
defaults. Override them per group/host or with `-e` on the command line:

```bash
ansible-playbook playbooks/pb_to_netbox.yaml \
  -e site_name=lab \
  -e netbox_discovery_create_cables=false
```

## 4. After the import

Optional cleanup helpers in `scripts/` (all support `--dry-run`):

```bash
python scripts/associate_unassigned_ips.py --dry-run
python scripts/set_primary_ips.py --dry-run
```

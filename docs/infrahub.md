# Sync discovery to Infrahub

Install the optional dependency and refresh the installed entry points:

```bash
uv sync --extra dev --extra infrahub
```

Select the sink and mapping (paths are relative to your working directory):

```bash
export SINK=infrahub
export INFRAHUB_ADDRESS=http://localhost:8000
export INFRAHUB_API_TOKEN='your-token'
export INFRAHUB_BRANCH=discovery-review
export INFRAHUB_MAPPING="$PWD/examples/infrahub/mapping.yaml"
cd nornir_sot
nornir-sot
```

Create the branch in Infrahub first. `main` is the default if no branch is set.
The sink checks branch existence and validates mapped kinds, writable attributes,
required fields, and relationship cardinality/peer types before collection.
It never installs or changes your schema. Infrahub-only runs do not need NetBox
credentials; `--from netbox --to infrahub` still requires them to read inventory.
`--from infrahub` reads the inventory from Infrahub (to any `--to`), using the
`infrahub_inventory` setting to find each device's name, IP and platform.
You can alternatively set `sink`, `infrahub_address`, `infrahub_token`,
`infrahub_branch`, and `infrahub_mapping` in settings, or pass the branch and
mapping per run with `--infrahub-branch` and `--infrahub-mapping`. Keep tokens out of Git.

To check the address, token, branch and mapping without collecting anything,
add `--check-sink`. It runs the same preflight as a real run, then exits. In the
web UI, this is the **Check connection** button in step 2 of a new run.

## Adapting the schema

Copy [the example mapping](../examples/infrahub/mapping.yaml) and edit it for your
schema. It targets `DcimDevice`, `InterfacePhysical`, `InterfaceVirtual`, and
`IpamIPAddress`, as observed on the local test instance. These names are examples,
not assumptions in the implementation.

Each ordered rule has:

- `name`: unique name used in reports.
- `collection`: `device`, `interfaces`, `ip_addresses`, `vrfs`, `lldp_neighbors`,
  `zones`, or `firewall_rules`.
- `kind`: the Infrahub node kind to create or update.
- `identity`: Infrahub query filters that uniquely identify an existing node.
  Include scope: interface name alone is not unique across devices. Ambiguous
  matches fail instead of choosing an arbitrary node.
  Identity values can use `related.<relationship-name>` to reference the ID of
  a resolved peer (for example `interface__ids: {source: related.interface}`).
  Relationships resolve before the identity lookup; this avoids unsupported
  nested filters through generic relationships.
- `attributes`: destination attribute names mapped to `{source: dotted.path}`
  or `{value: literal}`. Paths start with `item`, `result`, `settings`, or
  `start_time`. Custom discovery fields are available under `item.custom` and
  `result.custom`. Source paths are checked when each row is evaluated.
- `relationships`: each with a peer `kind` and `filters` using the same value
  syntax. On a cardinality-many relationship one filter may resolve to a list
  (`item.src_zones`): one peer is looked up per element, and the peers are added
  to the relationship. Peers already there are kept; nothing is removed. Put peer-creation rules first. A generic
  peer kind can resolve multiple compatible concrete kinds.
  Two generic kinds may overlap in concrete implementations; the server checks
  whether the actual resolved peer is valid for the relationship.
- `when`: optional source-path-to-literal equality tests; all must match.
- `update_existing`: defaults to true. False creates missing nodes but leaves
  existing nodes unchanged.

For example, add a manufacturer rule before a device-type rule, and resolve the
manufacturer through a relationship filter. For VRFs, adapt the namespace and
route-target relationships to your schema; the sample deliberately does not map
VRFs because their namespace is required and must be chosen by the operator.
IP identity must also include VRF/namespace scope when your model uses it.

Only mapped fields are updated. `null` attributes are omitted; empty strings,
false, and zero are written. `optional: true` on a relationship skips it when a
filter resolves to null or an empty string; a populated filter that matches no
peer is still an error. Missing paths, empty identity values, ambiguous matches,
and failed writes appear in the sync report and fail the device's sync.

## Firewalls: zones and rules

[`examples/infrahub/firewall-mapping.yaml`](../examples/infrahub/firewall-mapping.yaml)
maps FortiGate and PAN-OS firewalls to `DcimFirewall`, `FirewallZone` and
`FirewallPolicyRule`, with the manufacturer, device type, platform, interfaces,
addresses and primary IP. Rules are opt-in, so ask for them:

```bash
nornir-sot --to infrahub --infrahub-mapping ../examples/infrahub/firewall-mapping.yaml \
  --operations firewall_policies
```

Each `firewall_rules` row is vendor-neutral: `action` uses the PAN-OS words
(FortiOS `accept` arrives as `allow`), `key` is `<device>:<policy>:<id>` and is
unique across firewalls, and `description` carries the vendor's rule name and
comment. `zones` lists every zone a rule matches on, `any` included; zone names
are global in that schema, so one zone node is shared by every firewall that uses
the name.

## Behavior and limits

Repeated syncs look up existing nodes and write only changed mapped values.
Rules run in order, and SDK access is serialized within a run to prevent workers
racing to create shared objects. Independent processes still require schema
uniqueness constraints. A partial failure is reported; there is no transaction
across the entire device. Review the branch before merging.

There are no deletions, schema mutations, relationship clearing (a many-valued
relationship only gains peers), or implicit status/media translations.
Cable/LLDP mappings are possible only if your model can express them through the
supported attributes and relationships. The example does not create cables or set the
primary IP. Add explicit rules for the fields you intend discovery to own.

The SDK handles authentication and schema-aware CRUD; see the official
[SDK documentation](https://docs.infrahub.app/python-sdk/introduction).

## Live integration test

With the example schema installed and credentials exported, run:

```bash
INFRAHUB_LIVE_TEST=1 uv run --extra infrahub --extra dev pytest -s tests/integration/test_infrahub_live.py
```

This creates an isolated `discovery-test-*` branch, syncs a device, physical and
virtual interfaces, and an IP, then checks an unchanged repeat and a version
update. It prints the branch name and retains it for review, even if a check
fails. It does not merge into main. The test is skipped by default.

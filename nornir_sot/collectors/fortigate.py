"""
collectors/fortigate.py - Fortinet FortiGate firewalls, as a collector plugin.

Netmiko device_type ``fortinet``. There is no maintained NAPALM FortiOS driver,
so this reads the FortiOS CLI and parses it here:

  - facts        ``get system status``: hostname, model, serial, FortiOS version.
  - interfaces   ``get system interface`` (admin state, type and address of every
                 interface) merged with ``get system interface physical`` (link
                 state and speed of the ports).
  - firewall_policies  ``show firewall policy``, opt-in: the IPv4 policy table
                 as policy "firewall", in evaluation order (see _parse_policies()).

Not collected: LLDP (FortiOS 6.0 has no CLI for it), MAC addresses (one
``get hardware nic <port>`` per port) and VDOMs (a box with VDOMs enabled needs
``config global`` / ``config vdom`` around these commands).

FortiOS interface names (wan1, internal5, ssl.root) are the device's own, so
discovery.py stores them verbatim -- see VERBATIM_INTERFACE_PLATFORMS there.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import shlex
from typing import Any

from nornir_sot.collectors.netmiko_support import prompt_hostname, send
from nornir_sot.operations import (
    CollectParams,
    Facts,
    FirewallPolicies,
    Interfaces,
    OperationCollector,
    implements,
)
from nornir_sot.schemas import CollectedFacts

logger = logging.getLogger("discovery.collect.fortigate")

_STATUS = "get system status"
_INTERFACES = "get system interface"
_PHYSICAL = "get system interface physical"
_POLICIES = "show firewall policy"

# 'Version: FortiGate-60D v6.0.17,build0528,230605 (GA)'
_VERSION_RE = re.compile(r"^Version:\s*(?P<model>\S+)\s+v(?P<version>[\d.]+),(?P<build>build\d+)", re.M)
_FIELD_RE = r"^{}:\s*(?P<value>.+?)\s*$"

# Speed (Mbps) → NetBox type. FortiOS reports the speed, never the media.
_SPEED_TYPES = {
    100: "100base-tx",
    1000: "1000base-t",
    10000: "10gbase-x-sfpp",
    25000: "25gbase-x-sfp28",
    40000: "40gbase-x-qsfpp",
    100000: "100gbase-x-qsfp28",
}
# FortiOS interface 'type:' → NetBox type. Everything else (vlan, loopback,
# tunnel, vap-switch, switch...) is virtual.
_KIND_TYPES = {"aggregate": "lag", "redundant": "lag", "hard-switch": "bridge"}


def _send(task: Any, command: str) -> str:
    """
    Send a command and read up to the prompt learned at login. Netmiko's default
    first sends a bare newline and gives the prompt 10s to come back, and a
    FortiGate-60D, busy after 'get system interface', has taken longer than that.
    """
    conn = task.host.get_connection("netmiko", task.nornir.config)
    return send(task, command, expect_string=rf"{re.escape(conn.base_prompt)}[^\n]*[#$]\s*$")


def _field(output: str, name: str) -> str:
    match = re.search(_FIELD_RE.format(re.escape(name)), output, re.M)
    return match["value"] if match else ""


def _parse_status(output: str) -> dict[str, Any]:
    """NAPALM-shaped facts from 'get system status'."""
    version = _VERSION_RE.search(output)
    return {
        "hostname": _field(output, "Hostname"),
        "vendor": "Fortinet",
        "model": version["model"] if version else "",
        "os_version": f"{version['version']} {version['build']}" if version else "",
        "serial_number": _field(output, "Serial-Number"),
        "uptime": 0,  # not in this output
    }


def _blocks(output: str, header: str) -> dict[str, str]:
    """Split output into {interface name: its text} on lines like '== [ wan1 ]'."""
    parts = re.split(header, output, flags=re.M)
    # re.split with one group: [preamble, name1, body1, name2, body2, ...]
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def _parse_physical(output: str) -> dict[str, dict[str, Any]]:
    """{port: {'is_up', 'speed'}} from 'get system interface physical'."""
    ports = {}
    for name, body in _blocks(output, r"^\s*==\[(\S+)\]\s*$").items():
        speed = re.search(r"speed:\s*(\d+)Mbps", body)
        ports[name] = {
            "is_up": _field(body.replace("\t", ""), "status") == "up",
            "speed": int(speed[1]) if speed else 0,
        }
    return ports


def _parse_interfaces(
    output: str, physical: dict[str, dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    NAPALM-shaped interfaces and interfaces_ip from 'get system interface',
    with link state and speed taken from the physical-port output.

    'status:' here is the admin state; an interface that prints none (a PPPoE
    modem port) is treated as enabled, so it is inventoried rather than filtered.
    """
    interfaces: dict[str, Any] = {}
    interfaces_ip: dict[str, Any] = {}
    for name, body in _blocks(output, r"^==\s*\[\s*(\S+)\s*\]\s*$").items():
        kind_match = re.search(r"\btype:\s*(\S+)", body)
        kind = kind_match[1] if kind_match else ""
        enabled = not re.search(r"\bstatus:\s*down\b", body)
        port = physical.get(name, {})
        speed = port.get("speed", 0)
        if kind == "physical":
            nb_type = _SPEED_TYPES.get(speed, "other")
        else:
            nb_type = _KIND_TYPES.get(kind, "virtual")
        interfaces[name] = {
            "is_enabled": enabled,
            "is_up": port.get("is_up", enabled),
            "description": "",
            "mac_address": "",
            "mtu": 0,
            "speed": speed,
            "netbox_type": nb_type,
            "is_virtual": kind != "physical",
        }

        address = re.search(r"\bip:\s*(\S+)\s+(\S+)", body)
        if not address or address[1] == "0.0.0.0":
            continue
        try:
            parsed = ipaddress.ip_interface(f"{address[1]}/{address[2]}")
        except ValueError:
            logger.debug(f"Skipping unparsable address '{address[0]}' on {name}")
            continue
        interfaces_ip[name] = {"ipv4": {str(parsed.ip): {"prefix_length": parsed.network.prefixlen}}}
    return interfaces, interfaces_ip


# FortiOS policy keyword → FirewallPolicyFacts field. Every other key is kept as
# an extra, spelled with underscores ('profile-protocol-options' →
# profile_protocol_options).
_POLICY_FIELDS = {
    "srcintf": "src_zone",
    "dstintf": "dst_zone",
    "srcaddr": "l3_src",
    "dstaddr": "l3_dst",
    "service": "service",
    "action": "action",
    "schedule": "schedule",
    "logtraffic": "log",
}
# Fields that hold several values ('set service "HTTP" "HTTPS"').
_POLICY_LISTS = {"src_zone", "dst_zone", "l3_src", "l3_dst", "service", "users", "groups"}


def _parse_policies(output: str) -> list[dict[str, Any]]:
    """
    Rules out of 'show firewall policy', in evaluation order (the order they are
    listed, not their ids). 'show' leaves out settings at their default, so a
    rule with no 'set action' denies, one with no 'set status' is enabled and one
    with no 'set logtraffic' logs UTM events (FortiOS 6.0 defaults).
    """
    rules: list[dict[str, Any]] = []
    rule: dict[str, Any] | None = None
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("edit "):
            rule = {
                "id": shlex.split(line[5:])[0],
                "position": len(rules) + 1,
                "action": "deny",
                "enabled": True,
                "log": "utm",
            }
        elif line == "next" and rule is not None:
            rules.append(rule)
            rule = None
        elif rule is not None and line.startswith("set "):
            key, *values = shlex.split(line[4:])
            if key == "status":
                rule["enabled"] = values[:1] != ["disable"]
                continue
            field = _POLICY_FIELDS.get(key) or key.replace("-", "_")
            rule[field] = values if field in _POLICY_LISTS else " ".join(values)
    return rules


_PLATFORMS = ("fortigate", "fortinet", "fortios")


@implements(Facts, "netmiko", *_PLATFORMS)
def fortigate_facts(task: Any, params: CollectParams) -> CollectedFacts:
    facts = CollectedFacts()
    facts.facts = _parse_status(_send(task, _STATUS))
    if not facts.facts.hostname:
        facts.facts.hostname = prompt_hostname(task)
    return facts


@implements(Interfaces, "netmiko", *_PLATFORMS)
def fortigate_interfaces(task: Any, params: CollectParams) -> CollectedFacts:
    facts = CollectedFacts()
    physical = _parse_physical(_send(task, _PHYSICAL))
    facts.interfaces, facts.interfaces_ip = _parse_interfaces(_send(task, _INTERFACES), physical)
    if not facts.interfaces:
        # An access profile without System read access answers every command
        # with an error; say so rather than sync a firewall with no interfaces.
        raise RuntimeError(f"'{_INTERFACES}' listed no interfaces")
    return facts


@implements(FirewallPolicies, "netmiko", *_PLATFORMS)
def fortigate_firewall_policies(task: Any, params: CollectParams) -> CollectedFacts:
    output = _send(task, _POLICIES)
    # Without the config block this is an error ('command parse error',
    # a profile with no Firewall read access), not an empty policy table:
    # say so rather than report the firewall as wide open.
    if "config firewall policy" not in output:
        first = next((ln.strip() for ln in output.splitlines() if ln.strip()), "no output")
        raise RuntimeError(f"'{_POLICIES}': {first}")
    return CollectedFacts(firewall_policies={"firewall": _parse_policies(output)})


class FortiGateCollector(OperationCollector):
    """Collect a FortiGate over Netmiko, parsing the FortiOS CLI."""

    name = "fortigate"
    platforms = _PLATFORMS
    connection = "netmiko"
    description = "Fortinet FortiGate over SSH (FortiOS CLI)"

"""
collect_netmiko.py - Collect device facts over SSH with Netmiko.

For platforms NAPALM has no driver for. Output is shaped exactly like
collect_napalm() / collect_scrapli() so tasks/process.py stays
platform-agnostic.

Supported platforms:
  - srlinux  Nokia SR Linux (netmiko device_type ``nokia_srl``)
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from nornir.core.task import Task
from nornir_netmiko.tasks import netmiko_send_command

logger = logging.getLogger("discovery.collect")

_READ_TIMEOUT = 60


def collect_netmiko(task: Task, platform: str) -> dict[str, Any]:
    """Dispatch to the per-platform Netmiko collector."""
    collector = _COLLECTORS.get(platform.lower())
    if collector is None:
        supported = ", ".join(sorted(_COLLECTORS))
        raise ValueError(
            f"No Netmiko collector for platform '{platform}' (supported: {supported})"
        )
    return collector(task)


def _send(task: Task, command: str) -> str:
    result = task.run(
        task=netmiko_send_command, command_string=command, read_timeout=_READ_TIMEOUT
    )
    return result[0].result


# ── Nokia SR Linux ───────────────────────────────────────────────────

_SRL_VERSION = "show version"
_SRL_INTERFACES = "info from state /interface * | as json"
_SRL_IPV4 = "info from state /interface * subinterface * ipv4 | as json"
_SRL_IPV6 = "info from state /interface * subinterface * ipv6 | as json"
_SRL_LLDP = "info from state /system lldp interface * neighbor * | as json"

# 'show version' banner label → NAPALM facts key
_SRL_FACT_LABELS = {
    "Hostname": "hostname",
    "Chassis Type": "model",
    "Serial Number": "serial_number",
    "Software Version": "os_version",
}

_SPEED_MULTIPLIERS = {"M": 1, "G": 1000, "T": 1_000_000}


def _srl_json(output: str, command: str) -> dict[str, Any]:
    """
    SR Linux answers an unknown path by printing "Parsing error: ..." or
    "Error: ..." on stdout and still exiting 0, so the command looks like it
    succeeded. Anything that isn't a JSON object is one of those messages.
    """
    text = output.strip()
    if not text.startswith("{"):
        raise ValueError(f"'{command}' returned no JSON: {text[:200]}")
    return json.loads(text)


def _srl_speed_mbps(port_speed: str | None) -> int:
    """'100G' → 100000. Mbps, matching what NAPALM reports."""
    if not port_speed:
        return 0
    match = re.fullmatch(r"(\d+)([MGT])", port_speed.strip().upper())
    if not match:
        return 0
    return int(match.group(1)) * _SPEED_MULTIPLIERS[match.group(2)]


def _srl_facts(output: str) -> dict[str, Any]:
    """Parse the 'Label : Value' banner emitted by 'show version'."""
    facts: dict[str, Any] = {
        "hostname": "",
        "model": "Unknown",
        "serial_number": "",
        "os_version": "",
        "vendor": "Nokia",
        "fqdn": "",
        "uptime": 0,
    }
    for line in output.splitlines():
        label, sep, value = line.partition(":")
        if not sep:
            continue
        key = _SRL_FACT_LABELS.get(label.strip())
        if key:
            facts[key] = value.strip()

    facts["fqdn"] = facts["hostname"]
    return facts


def _srl_interfaces(payload: dict[str, Any]) -> dict[str, Any]:
    interfaces: dict[str, Any] = {}
    for intf in payload.get("interface", []) or []:
        name = intf.get("name")
        if not name:
            continue
        ethernet = intf.get("ethernet") or {}
        interfaces[name] = {
            "is_enabled": intf.get("admin-state") == "enable",
            "is_up": intf.get("oper-state") == "up",
            # SR Linux emits JSON null, not "", for an unset description.
            "description": intf.get("description") or "",
            "mac_address": ethernet.get("hw-mac-address") or "",
            "mtu": intf.get("mtu") or 1500,
            "speed": _srl_speed_mbps(ethernet.get("port-speed")),
        }
    return interfaces


def _srl_addresses(payload: dict[str, Any], family: str) -> dict[str, Any]:
    """
    SR Linux carries addresses on subinterfaces (mgmt0.0, ethernet-1/1.0), but
    only the parent interfaces exist in NetBox — they are what /interface
    returns. Collapse each address onto its parent.

    IPv6 link-local is dropped: every interface has one, it is derived from the
    MAC, and it says nothing a NetBox user would want to read.
    """
    result: dict[str, Any] = {}
    for intf in payload.get("interface", []) or []:
        name = intf.get("name")
        if not name:
            continue
        for subinterface in intf.get("subinterface", []) or []:
            for entry in (subinterface.get(family) or {}).get("address", []) or []:
                prefix = entry.get("ip-prefix", "")
                address, sep, length = prefix.partition("/")
                if not sep:
                    continue
                if family == "ipv6" and address.lower().startswith("fe80:"):
                    continue
                result.setdefault(name, {}).setdefault(family, {})[address] = {
                    "prefix_length": int(length)
                }
    return result


def _srl_lldp(payload: dict[str, Any]) -> tuple[dict[str, list], dict[str, list]]:
    neighbors: dict[str, list] = {}
    details: dict[str, list] = {}

    lldp_interfaces = (
        payload.get("system", {}).get("lldp", {}).get("interface", []) or []
    )
    for intf in lldp_interfaces:
        local = intf.get("name")
        for neighbor in intf.get("neighbor", []) or []:
            remote = neighbor.get("system-name") or ""
            port = neighbor.get("port-id") or ""
            if not local or not remote or not port:
                continue
            neighbors.setdefault(local, []).append({"hostname": remote, "port": port})
            details.setdefault(local, []).append({
                "remote_system_name": remote,
                "remote_port_id": port,
                "remote_system_description": neighbor.get("system-description") or "",
                "remote_chassis_id": neighbor.get("chassis-id") or "",
                "remote_port_description": neighbor.get("port-description") or "",
            })

    return neighbors, details


def _collect_srlinux(task: Task) -> dict[str, Any]:
    hostname = task.host.name

    napalm_data: dict[str, Any] = {
        "facts": {},
        "interfaces": {},
        "interfaces_ip": {},
        "lldp_neighbors": {},
        "lldp_neighbors_detail": {},
    }

    napalm_data["facts"] = _srl_facts(_send(task, _SRL_VERSION))
    napalm_data["interfaces"] = _srl_interfaces(
        _srl_json(_send(task, _SRL_INTERFACES), _SRL_INTERFACES)
    )

    # An unaddressed or LLDP-less device answers these with an error banner
    # rather than an empty object, so a failure here is not a collection
    # failure.
    for family, command in (("ipv4", _SRL_IPV4), ("ipv6", _SRL_IPV6)):
        try:
            payload = _srl_json(_send(task, command), command)
        except Exception as e:
            logger.debug(f"[{hostname}] no {family} addresses: {e}")
            continue
        for name, families in _srl_addresses(payload, family).items():
            napalm_data["interfaces_ip"].setdefault(name, {}).update(families)

    try:
        payload = _srl_json(_send(task, _SRL_LLDP), _SRL_LLDP)
        neighbors, details = _srl_lldp(payload)
        napalm_data["lldp_neighbors"] = neighbors
        napalm_data["lldp_neighbors_detail"] = details
    except Exception as e:
        logger.debug(f"[{hostname}] no LLDP neighbors: {e}")

    facts = napalm_data["facts"]
    logger.info(
        f"[{hostname}] Netmiko OK: "
        f"hostname={facts.get('hostname', '?')}, "
        f"model={facts.get('model', '?')}, "
        f"{len(napalm_data['interfaces'])} interfaces, "
        f"{len(napalm_data['interfaces_ip'])} with IPs, "
        f"{len(napalm_data['lldp_neighbors'])} LLDP neighbors"
    )
    return napalm_data


_COLLECTORS = {"srlinux": _collect_srlinux}

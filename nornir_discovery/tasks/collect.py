"""
collect.py - Collect device facts via NAPALM or Scrapli.
Equivalent to: roles/autonetops_discovery_to_netbox/tasks/collect_facts.yml

Supports two collection backends:
  - napalm  (default) – uses nornir_napalm
  - scrapli            – uses nornir_scrapli + Genie (preferred) / TextFSM (fallback)
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from nornir.core.exceptions import NornirSubTaskError
from nornir.core.task import Task
from nornir_napalm.plugins.tasks import napalm_get

logger = logging.getLogger("discovery.collect")

# ── Platform mappings ────────────────────────────────────────────────

# Maps our platform names → Genie platform identifiers
_GENIE_PLATFORM_MAP = {
    "ios": "iosxe",
    "iosxe": "iosxe",
    "iosxr": "iosxr",
    "nxos": "nxos",
    "nxos_ssh": "nxos",
    "eos": "eos",
}

# Maps our platform names → ntc-templates platform identifiers
_TEXTFSM_PLATFORM_MAP = {
    "ios": "cisco_ios",
    "iosxe": "cisco_ios",
    "iosxr": "cisco_xr",
    "nxos": "cisco_nxos",
    "nxos_ssh": "cisco_nxos",
    "eos": "arista_eos",
}


def _unwrap(exc: Exception) -> Exception:
    """
    NornirSubTaskError stringifies to just "Subtask: napalm_get (failed)".
    Dig out the driver exception it wraps, so failures are diagnosable.
    """
    if isinstance(exc, NornirSubTaskError):
        for result in exc.result:
            if result.exception:
                return result.exception
    return exc


def _genie_platform(platform: str) -> str:
    return _GENIE_PLATFORM_MAP.get(platform.lower(), "iosxe")


def _textfsm_platform(platform: str) -> str:
    return _TEXTFSM_PLATFORM_MAP.get(platform.lower(), "cisco_ios")


# ── NAPALM collection ────────────────────────────────────────────────


def collect_napalm(
    task: Task,
    getters: list[str],
    max_retries: int = 2,
    retry_delay: int = 5,
) -> dict[str, Any]:
    """
    Collect facts via NAPALM with retry support.
    Mirrors the Ansible napalm_get_facts task with retries/delay.
    """
    hostname = task.host.name
    last_error = None

    for attempt in range(1, max_retries + 1):
        try:
            logger.info(f"[{hostname}] NAPALM collection attempt {attempt}/{max_retries}")
            result = task.run(task=napalm_get, getters=getters)
            napalm_data = result[0].result

            if "facts" not in napalm_data or "interfaces" not in napalm_data:
                raise ValueError("Required NAPALM facts (facts, interfaces) were not collected")

            logger.info(
                f"[{hostname}] NAPALM OK: "
                f"hostname={napalm_data['facts'].get('hostname', '?')}, "
                f"model={napalm_data['facts'].get('model', '?')}, "
                f"{len(napalm_data.get('interfaces', {}))} interfaces, "
                f"{len(napalm_data.get('interfaces_ip', {}))} with IPs, "
                f"{len(napalm_data.get('lldp_neighbors', {}))} LLDP neighbors"
            )

            # Supplement with CDP neighbors via Scrapli (LLDP takes precedence)
            _enrich_with_cdp(task, napalm_data)

            return napalm_data

        except Exception as e:
            last_error = _unwrap(e)
            logger.warning(
                f"[{hostname}] NAPALM attempt {attempt} failed: "
                f"{type(last_error).__name__}: {last_error}"
            )
            if attempt < max_retries:
                logger.info(f"[{hostname}] Retrying in {retry_delay}s...")
                time.sleep(retry_delay)

    raise RuntimeError(
        f"NAPALM fact collection failed after {max_retries} attempts for {hostname}: {last_error}"
    )


def _enrich_with_cdp(task: Task, napalm_data: dict[str, Any]) -> None:
    """
    Supplement NAPALM-collected neighbor data with CDP via Scrapli.
    Runs 'show cdp neighbors detail', parses with Genie/TextFSM, and merges
    any interfaces not already discovered by LLDP into lldp_neighbors /
    lldp_neighbors_detail. LLDP always takes precedence on the same interface.
    Called inline after a successful NAPALM collection.
    """
    from nornir_scrapli.tasks import send_command

    hostname = task.host.name
    platform = (task.host.platform or "ios").lower()
    genie_plat = _genie_platform(platform)
    textfsm_plat = _textfsm_platform(platform)

    try:
        r = task.run(task=send_command, command="show cdp neighbors detail", strip_prompt=True)
        parsed, parser = _parse_response(r[0], "show cdp neighbors detail", hostname, genie_plat, textfsm_plat)
        cdp, cdp_details = _convert_cdp(parsed, parser)

        merged = 0
        for intf, nbrs in cdp.items():
            if intf not in napalm_data["lldp_neighbors"]:
                napalm_data["lldp_neighbors"][intf] = nbrs
                napalm_data["lldp_neighbors_detail"][intf] = cdp_details.get(intf, [])
                merged += 1

        logger.info(
            f"[{hostname}] CDP via Scrapli ({parser}): "
            f"{len(cdp)} neighbors found, {merged} merged (not already in LLDP)"
        )
    except Exception as e:
        logger.debug(f"[{hostname}] CDP enrichment skipped: {e}")


# ── Scrapli collection ───────────────────────────────────────────────


def collect_scrapli(task: Task, platform: str) -> dict[str, Any]:
    """
    Collect facts via Scrapli, parsing with Genie (preferred) then TextFSM
    fallback. All output is converted to a NAPALM-compatible dict structure.
    """
    from nornir_scrapli.tasks import send_command

    hostname = task.host.name
    platform_lower = platform.lower()
    genie_plat = _genie_platform(platform_lower)
    textfsm_plat = _textfsm_platform(platform_lower)

    logger.info(f"[{hostname}] Collecting via Scrapli (genie={genie_plat}, textfsm={textfsm_plat})")

    napalm_data: dict[str, Any] = {
        "facts": {},
        "interfaces": {},
        "interfaces_ip": {},
        "lldp_neighbors": {},
        "lldp_neighbors_detail": {},
    }

    # ── show version → facts ─────────────────────────────────────────
    try:
        r = task.run(task=send_command, command="show version", strip_prompt=True)
        parsed, parser = _parse_response(r[0], "show version", hostname, genie_plat, textfsm_plat)
        napalm_data["facts"] = _convert_facts(parsed, parser, platform_lower)
        logger.info(f"[{hostname}] show version parsed via {parser}")
    except Exception as e:
        logger.warning(f"[{hostname}] show version failed: {e}")

    # ── show interfaces → interfaces ─────────────────────────────────
    show_intf_cmd = "show interface" if "nx" in platform_lower else "show interfaces"
    try:
        r = task.run(task=send_command, command=show_intf_cmd, strip_prompt=True)
        parsed, parser = _parse_response(r[0], show_intf_cmd, hostname, genie_plat, textfsm_plat)
        napalm_data["interfaces"] = _convert_interfaces(parsed, parser)
        logger.info(f"[{hostname}] {show_intf_cmd} parsed via {parser}: {len(napalm_data['interfaces'])} interfaces")
    except Exception as e:
        logger.warning(f"[{hostname}] {show_intf_cmd} failed: {e}")

    # ── show ip interface → interfaces_ip ────────────────────────────
    show_ip_cmd = "show ip interface" if "nx" not in platform_lower else "show ip interface"
    try:
        r = task.run(task=send_command, command=show_ip_cmd, strip_prompt=True)
        parsed, parser = _parse_response(r[0], show_ip_cmd, hostname, genie_plat, textfsm_plat)
        napalm_data["interfaces_ip"] = _convert_interfaces_ip(parsed, parser)
        logger.info(f"[{hostname}] {show_ip_cmd} parsed via {parser}: {len(napalm_data['interfaces_ip'])} IPs")
    except Exception as e:
        logger.warning(f"[{hostname}] {show_ip_cmd} failed: {e}")

    # ── show lldp neighbors detail → lldp ────────────────────────────
    try:
        r = task.run(task=send_command, command="show lldp neighbors detail", strip_prompt=True)
        parsed, parser = _parse_response(r[0], "show lldp neighbors detail", hostname, genie_plat, textfsm_plat)
        lldp, details = _convert_lldp(parsed, parser)
        napalm_data["lldp_neighbors"] = lldp
        napalm_data["lldp_neighbors_detail"] = details
        logger.info(f"[{hostname}] show lldp neighbors detail parsed via {parser}: {len(lldp)} neighbors")
    except Exception as e:
        logger.warning(f"[{hostname}] show lldp neighbors detail failed: {e}")

    # ── show cdp neighbors detail → merged into lldp_neighbors ───────
    try:
        r = task.run(task=send_command, command="show cdp neighbors detail", strip_prompt=True)
        parsed, parser = _parse_response(r[0], "show cdp neighbors detail", hostname, genie_plat, textfsm_plat)
        cdp, cdp_details = _convert_cdp(parsed, parser)
        # Merge CDP into LLDP dicts (LLDP takes precedence if same interface)
        for intf, nbrs in cdp.items():
            if intf not in napalm_data["lldp_neighbors"]:
                napalm_data["lldp_neighbors"][intf] = nbrs
        for intf, det in cdp_details.items():
            if intf not in napalm_data["lldp_neighbors_detail"]:
                napalm_data["lldp_neighbors_detail"][intf] = det
        logger.info(f"[{hostname}] show cdp neighbors detail parsed via {parser}: {len(cdp)} neighbors")
    except Exception as e:
        logger.warning(f"[{hostname}] show cdp neighbors detail failed: {e}")

    logger.info(
        f"[{hostname}] Scrapli collection done: "
        f"{len(napalm_data['interfaces'])} interfaces, "
        f"{len(napalm_data['interfaces_ip'])} with IPs, "
        f"{len(napalm_data['lldp_neighbors'])} LLDP neighbors"
    )
    return napalm_data


# ── Parser dispatch ──────────────────────────────────────────────────


def _parse_response(
    result: Any,
    command: str,
    hostname: str,
    genie_platform: str,
    textfsm_platform: str,
) -> tuple[Any, str]:
    """
    Try Genie first, fall back to TextFSM.
    Returns (parsed_data, parser_name).
    """
    scrapli_resp = getattr(result, "scrapli_response", None)

    # 1. Try Genie
    if scrapli_resp is not None:
        try:
            parsed = scrapli_resp.genie_parse_output(platform=genie_platform)
            if parsed:
                return parsed, "genie"
        except Exception as e:
            logger.debug(f"[{hostname}] Genie failed for '{command}': {e}")

    # 2. Try TextFSM
    if scrapli_resp is not None:
        try:
            parsed = scrapli_resp.textfsm_parse_output(platform=textfsm_platform, command=command)
            if parsed:
                return parsed, "textfsm"
        except Exception as e:
            logger.debug(f"[{hostname}] TextFSM failed for '{command}': {e}")

    # 3. Return raw string as last resort
    raw = result.result if hasattr(result, "result") else str(result)
    logger.debug(f"[{hostname}] Both parsers failed for '{command}', returning raw output")
    return raw, "raw"


# ── Converters: Genie/TextFSM → NAPALM format ───────────────────────


def _convert_facts(parsed: Any, parser: str, platform: str) -> dict[str, Any]:
    """Convert Genie dict or TextFSM list to NAPALM facts dict."""
    facts: dict[str, Any] = {
        "hostname": "",
        "model": "Unknown",
        "serial_number": "",
        "os_version": "",
        "vendor": "",
        "fqdn": "",
        "uptime": 0,
    }

    if parser == "genie" and isinstance(parsed, dict):
        # Genie: {"version": {...}} for IOS/NX-OS/EOS
        ver = parsed.get("version", parsed)  # EOS uses top-level keys
        facts["hostname"] = ver.get("hostname", "")
        facts["fqdn"] = ver.get("hostname", "")
        facts["os_version"] = (
            ver.get("version", "")
            or ver.get("software_version", "")
            or ver.get("system_version", "")
        )
        facts["model"] = (
            ver.get("platform", "")
            or ver.get("chassis", "")
            or ver.get("hardware", [{}])[0] if isinstance(ver.get("hardware"), list) else ver.get("hardware", "")
        )
        serials = ver.get("processor_board_id", "") or ver.get("serial_number", "")
        if isinstance(serials, list):
            serials = serials[0] if serials else ""
        facts["serial_number"] = serials or ""

        # Vendor from platform
        if "ios" in platform or "nx" in platform:
            facts["vendor"] = "Cisco"
        elif "eos" in platform:
            facts["vendor"] = "Arista"
        elif "junos" in platform:
            facts["vendor"] = "Juniper"

    elif parser == "textfsm" and isinstance(parsed, list) and parsed:
        row = parsed[0]
        facts["hostname"] = row.get("HOSTNAME", "")
        facts["fqdn"] = row.get("HOSTNAME", "")
        facts["os_version"] = row.get("VERSION", "")
        hw = row.get("HARDWARE", [])
        facts["model"] = hw[0] if isinstance(hw, list) and hw else hw or "Unknown"
        serials = row.get("SERIAL", [])
        facts["serial_number"] = serials[0] if isinstance(serials, list) and serials else serials or ""

        if "ios" in platform or "nx" in platform:
            facts["vendor"] = "Cisco"
        elif "eos" in platform:
            facts["vendor"] = "Arista"
        elif "junos" in platform:
            facts["vendor"] = "Juniper"

    return facts


def _convert_interfaces(parsed: Any, parser: str) -> dict[str, Any]:
    """Convert Genie dict or TextFSM list to NAPALM interfaces dict."""
    interfaces: dict[str, Any] = {}

    if parser == "genie" and isinstance(parsed, dict):
        for name, data in parsed.items():
            enabled = data.get("enabled", True)
            oper = data.get("oper_status", data.get("line_protocol", "")).lower() == "up"
            bw = data.get("bandwidth", 0)
            speed = int(bw) // 1000 if bw else 0  # bandwidth is in kbps → convert to Mbps
            interfaces[name] = {
                "is_enabled": enabled,
                "is_up": oper,
                "description": data.get("description", ""),
                "mac_address": data.get("mac_address", data.get("phys_address", "")),
                "mtu": data.get("mtu", 1500),
                "speed": speed,
            }

    elif parser == "textfsm" and isinstance(parsed, list):
        for row in parsed:
            name = row.get("INTERFACE", "")
            if not name:
                continue
            enabled = row.get("LINK_STATUS", "").lower() == "up"
            oper = row.get("PROTOCOL_STATUS", "").lower() == "up"
            try:
                speed = int(row.get("BANDWIDTH", "0").split()[0]) // 1000
            except (ValueError, IndexError, AttributeError):
                speed = 0
            interfaces[name] = {
                "is_enabled": enabled,
                "is_up": oper,
                "description": row.get("DESCRIPTION", ""),
                "mac_address": row.get("ADDRESS", row.get("BIA", "")),
                "mtu": int(row.get("MTU", 1500) or 1500),
                "speed": speed,
            }

    return interfaces


def _convert_interfaces_ip(parsed: Any, parser: str) -> dict[str, Any]:
    """Convert Genie dict or TextFSM list to NAPALM interfaces_ip dict."""
    interfaces_ip: dict[str, Any] = {}

    if parser == "genie" and isinstance(parsed, dict):
        # Genie show ip interface: {"GigabitEthernet0/0": {"ipv4": {"10.0.0.1": {"prefix_length": 24}}}}
        for name, data in parsed.items():
            entry: dict[str, Any] = {}
            ipv4 = data.get("ipv4", {})
            if ipv4:
                entry["ipv4"] = {
                    addr: {"prefix_length": info.get("prefix_length", 32)}
                    for addr, info in ipv4.items()
                }
            ipv6 = data.get("ipv6", {})
            if ipv6:
                entry["ipv6"] = {
                    addr: {"prefix_length": info.get("prefix_length", 128)}
                    for addr, info in ipv6.items()
                }
            if entry:
                interfaces_ip[name] = entry

    elif parser == "textfsm" and isinstance(parsed, list):
        for row in parsed:
            name = row.get("INTERFACE", row.get("INTF", ""))
            ip = row.get("IP_ADDRESS", row.get("IPADDR", ""))
            if not name or not ip or ip == "unassigned":
                continue
            # TextFSM typically gives address without prefix - default /32 unless mask given
            mask = row.get("PREFIX_LENGTH", row.get("MASK", ""))
            try:
                prefix_len = int(mask) if mask else 32
            except ValueError:
                prefix_len = 32
            interfaces_ip.setdefault(name, {}).setdefault("ipv4", {})[ip] = {
                "prefix_length": prefix_len
            }

    return interfaces_ip


def _convert_lldp(parsed: Any, parser: str) -> tuple[dict[str, list], dict[str, list]]:
    """Convert Genie dict or TextFSM list to NAPALM lldp_neighbors + lldp_neighbors_detail."""
    neighbors: dict[str, list] = {}
    details: dict[str, list] = {}

    if parser == "genie" and isinstance(parsed, dict):
        # Genie: {"interfaces": {"Gi0/0": {"port_id": {"Gi0/1": {"neighbors": {"R2": {...}}}}}}}
        for local_intf, intf_data in parsed.get("interfaces", {}).items():
            for port_id, port_data in intf_data.get("port_id", {}).items():
                for remote_name, nbr_data in port_data.get("neighbors", {}).items():
                    neighbors.setdefault(local_intf, []).append({
                        "hostname": remote_name,
                        "port": port_id,
                    })
                    details.setdefault(local_intf, []).append({
                        "remote_system_name": remote_name,
                        "remote_port_id": port_id,
                        "remote_system_description": nbr_data.get("system_description", ""),
                        "remote_chassis_id": nbr_data.get("chassis_id", ""),
                        "remote_port_description": nbr_data.get("port_description", ""),
                    })

    elif parser == "textfsm" and isinstance(parsed, list):
        for row in parsed:
            local_intf = row.get("LOCAL_INTERFACE", "")
            remote_host = row.get("NEIGHBOR", row.get("SYSTEM_NAME", ""))
            remote_port = row.get("NEIGHBOR_INTERFACE", row.get("PORT_ID", ""))
            if not local_intf or not remote_host:
                continue
            neighbors.setdefault(local_intf, []).append({
                "hostname": remote_host,
                "port": remote_port,
            })
            details.setdefault(local_intf, []).append({
                "remote_system_name": remote_host,
                "remote_port_id": remote_port,
                "remote_system_description": row.get("SYSTEM_DESCRIPTION", ""),
                "remote_chassis_id": row.get("CHASSIS_ID", ""),
                "remote_port_description": row.get("PORT_DESCRIPTION", ""),
            })

    return neighbors, details


def _convert_cdp(parsed: Any, parser: str) -> tuple[dict[str, list], dict[str, list]]:
    """Convert Genie dict or TextFSM list to NAPALM-style lldp_neighbors + detail from CDP."""
    neighbors: dict[str, list] = {}
    details: dict[str, list] = {}

    if parser == "genie" and isinstance(parsed, dict):
        # Genie: {"index": {1: {"local_interface": "Gi0/0", "device_id": "R2", "port_id": "Gi0/1", ...}}}
        for entry in parsed.get("index", {}).values():
            local_intf = entry.get("local_interface", "")
            remote_host = entry.get("device_id", "").split(".")[0]  # strip domain
            remote_port = entry.get("port_id", "")
            if not local_intf or not remote_host:
                continue
            neighbors.setdefault(local_intf, []).append({
                "hostname": remote_host,
                "port": remote_port,
            })
            details.setdefault(local_intf, []).append({
                "remote_system_name": remote_host,
                "remote_port_id": remote_port,
                "remote_system_description": entry.get("software_version", ""),
                "remote_chassis_id": entry.get("management_addresses", {}).get("ipv4", ""),
                "remote_port_description": entry.get("interface_addresses", {}).get("ipv4", ""),
            })

    elif parser == "textfsm" and isinstance(parsed, list):
        for row in parsed:
            local_intf = row.get("LOCAL_INTERFACE", "")
            remote_host = row.get("NEIGHBOR", row.get("DESTINATION_HOST", "")).split(".")[0]
            remote_port = row.get("NEIGHBOR_INTERFACE", row.get("REMOTE_PORT", ""))
            if not local_intf or not remote_host:
                continue
            neighbors.setdefault(local_intf, []).append({
                "hostname": remote_host,
                "port": remote_port,
            })
            details.setdefault(local_intf, []).append({
                "remote_system_name": remote_host,
                "remote_port_id": remote_port,
                "remote_system_description": row.get("SOFTWARE_VERSION", row.get("CAPABILITIES", "")),
                "remote_chassis_id": row.get("MANAGEMENT_IP", ""),
                "remote_port_description": "",
            })

    return neighbors, details


# ── Save raw data ────────────────────────────────────────────────────


def save_raw_data(hostname: str, napalm_data: dict, output_dir: str = "/tmp/netbox_discovery"):
    """Optionally save collected raw data to JSON for debugging."""
    path = Path(output_dir)
    path.mkdir(parents=True, exist_ok=True)
    filepath = path / f"{hostname}_napalm_raw.json"
    filepath.write_text(json.dumps(napalm_data, indent=2, default=str))
    logger.info(f"[{hostname}] Raw data saved to {filepath}")

"""
collect.py - Collect device facts via NAPALM or Scrapli.
Equivalent to: roles/autonetops_discovery_to_netbox/tasks/collect_facts.yml

Supports two collection backends:
  - napalm  (default) – uses nornir_napalm
  - scrapli            – uses nornir_scrapli for show commands, then parses
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from nornir.core.task import Result, Task
from nornir_napalm.plugins.tasks import napalm_get

logger = logging.getLogger("discovery.collect")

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
    host = task.host
    hostname = host.name
    last_error = None

    for attempt in range(1, max_retries + 1):
        try:
            logger.info(f"[{hostname}] NAPALM collection attempt {attempt}/{max_retries}")
            result = task.run(task=napalm_get, getters=getters)
            napalm_data = result[0].result

            # Validate we got the minimum required data
            if "facts" not in napalm_data or "interfaces" not in napalm_data:
                raise ValueError("Required NAPALM facts (facts, interfaces) were not collected")

            logger.info(
                f"[{hostname}] NAPALM collection successful: "
                f"hostname={napalm_data['facts'].get('hostname', '?')}, "
                f"model={napalm_data['facts'].get('model', '?')}, "
                f"{len(napalm_data.get('interfaces', {}))} interfaces, "
                f"{len(napalm_data.get('interfaces_ip', {}))} interfaces with IPs, "
                f"{len(napalm_data.get('lldp_neighbors', {}))} LLDP neighbors"
            )
            return napalm_data

        except Exception as e:
            last_error = e
            logger.warning(f"[{hostname}] NAPALM attempt {attempt} failed: {e}")
            if attempt < max_retries:
                import time
                logger.info(f"[{hostname}] Retrying in {retry_delay}s...")
                time.sleep(retry_delay)

    raise RuntimeError(
        f"NAPALM fact collection failed after {max_retries} attempts for {hostname}: {last_error}"
    )


# ── Scrapli collection ───────────────────────────────────────────────

def collect_scrapli(task: Task, platform: str) -> dict[str, Any]:
    """
    Collect facts via Scrapli show commands and parse into NAPALM-compatible
    dict structure. Useful when NAPALM drivers are unavailable or unreliable.
    """
    from nornir_scrapli.tasks import send_command

    host = task.host
    hostname = host.name
    logger.info(f"[{hostname}] Collecting facts via Scrapli...")

    napalm_data: dict[str, Any] = {
        "facts": {},
        "interfaces": {},
        "interfaces_ip": {},
        "lldp_neighbors": {},
        "lldp_neighbors_detail": {},
    }

    # ── Gather "show" outputs ────────────────────────────────────────
    platform_lower = platform.lower()

    # Facts (show version)
    try:
        ver_result = task.run(
            task=send_command, command="show version", strip_prompt=True
        )
        ver_output = ver_result[0].result
        napalm_data["facts"] = _parse_show_version(ver_output, platform_lower)
    except Exception as e:
        logger.warning(f"[{hostname}] show version failed: {e}")

    # Interfaces
    try:
        intf_result = task.run(
            task=send_command,
            command="show interfaces" if "nx" not in platform_lower else "show interface",
            strip_prompt=True,
        )
        napalm_data["interfaces"] = _parse_interfaces_brief(
            task, platform_lower
        )
    except Exception as e:
        logger.warning(f"[{hostname}] show interfaces failed: {e}")

    # IP interfaces
    try:
        ip_cmd = "show ip interface brief"
        ip_result = task.run(task=send_command, command=ip_cmd, strip_prompt=True)
        napalm_data["interfaces_ip"] = _parse_ip_interfaces(
            ip_result[0].result, platform_lower
        )
    except Exception as e:
        logger.warning(f"[{hostname}] show ip interface brief failed: {e}")

    # LLDP neighbors
    try:
        lldp_result = task.run(
            task=send_command, command="show lldp neighbors detail", strip_prompt=True
        )
        neighbors, details = _parse_lldp(lldp_result[0].result, platform_lower)
        napalm_data["lldp_neighbors"] = neighbors
        napalm_data["lldp_neighbors_detail"] = details
    except Exception as e:
        logger.warning(f"[{hostname}] show lldp neighbors failed: {e}")

    logger.info(
        f"[{hostname}] Scrapli collection done: "
        f"{len(napalm_data['interfaces'])} interfaces, "
        f"{len(napalm_data['lldp_neighbors'])} LLDP neighbors"
    )
    return napalm_data


# ── Scrapli parsers (basic) ──────────────────────────────────────────

def _parse_show_version(output: str, platform: str) -> dict:
    """Extract hostname, model, serial, os_version, vendor from show version."""
    import re

    facts: dict[str, Any] = {
        "hostname": "",
        "model": "Unknown",
        "serial_number": "",
        "os_version": "",
        "vendor": "",
        "fqdn": "",
        "uptime": 0,
    }

    if "ios" in platform or "iosxe" in platform:
        facts["vendor"] = "Cisco"
        m = re.search(r"^(\S+)\s+uptime is", output, re.MULTILINE)
        if m:
            facts["hostname"] = m.group(1)
            facts["fqdn"] = m.group(1)
        m = re.search(r"[Cc]isco\s+(\S+).*memory", output)
        if m:
            facts["model"] = m.group(1)
        m = re.search(r"[Pp]rocessor board ID\s+(\S+)", output)
        if m:
            facts["serial_number"] = m.group(1)
        m = re.search(r"Version\s+([\S]+)", output)
        if m:
            facts["os_version"] = m.group(1).rstrip(",")

    elif "eos" in platform:
        facts["vendor"] = "Arista"
        m = re.search(r"Arista\s+(\S+)", output)
        if m:
            facts["model"] = m.group(1)
        m = re.search(r"Serial number:\s+(\S+)", output)
        if m:
            facts["serial_number"] = m.group(1)
        m = re.search(r"Software image version:\s+(\S+)", output)
        if m:
            facts["os_version"] = m.group(1)

    elif "nxos" in platform or "nx" in platform:
        facts["vendor"] = "Cisco"
        m = re.search(r"Device name:\s+(\S+)", output)
        if m:
            facts["hostname"] = m.group(1)
            facts["fqdn"] = m.group(1)
        m = re.search(r"[Cc]isco Nexus\S*\s+(\S+)", output)
        if m:
            facts["model"] = m.group(1)
        m = re.search(r"Processor Board ID\s+(\S+)", output)
        if m:
            facts["serial_number"] = m.group(1)
        m = re.search(r"system:\s+version\s+(\S+)", output)
        if not m:
            m = re.search(r"NXOS:\s+version\s+(\S+)", output)
        if m:
            facts["os_version"] = m.group(1)

    return facts


def _parse_interfaces_brief(task: Task, platform: str) -> dict:
    """Parse 'show ip interface brief' into NAPALM-style interfaces dict."""
    from nornir_scrapli.tasks import send_command

    interfaces = {}
    try:
        result = task.run(
            task=send_command, command="show ip interface brief", strip_prompt=True
        )
        for line in result[0].result.splitlines():
            parts = line.split()
            if len(parts) >= 2 and not line.startswith("Interface"):
                name = parts[0]
                ip = parts[1] if len(parts) > 1 else ""
                status = "up" if "up" in line.lower() else "down"
                interfaces[name] = {
                    "is_enabled": status == "up",
                    "is_up": status == "up",
                    "description": "",
                    "mac_address": "",
                    "mtu": 1500,
                    "speed": 0,
                }
    except Exception:
        pass
    return interfaces


def _parse_ip_interfaces(output: str, platform: str) -> dict:
    """Parse IP interface info into NAPALM-style interfaces_ip dict."""
    import re
    interfaces_ip: dict[str, dict] = {}

    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            name = parts[0]
            ip = parts[1]
            if re.match(r"\d+\.\d+\.\d+\.\d+", ip) and ip != "unassigned":
                interfaces_ip[name] = {
                    "ipv4": {ip: {"prefix_length": 24}}  # default /24 when unknown
                }

    return interfaces_ip


def _parse_lldp(output: str, platform: str) -> tuple[dict, dict]:
    """Parse LLDP neighbor detail into NAPALM-style dicts."""
    import re
    neighbors: dict[str, list] = {}
    details: dict[str, list] = {}

    # Simple block-based parser for "show lldp neighbors detail"
    blocks = re.split(r"(?=Local Intf:|Local Interface:)", output)

    for block in blocks:
        local_m = re.search(r"Local Intf(?:erface)?:\s*(\S+)", block)
        if not local_m:
            continue
        local_intf = local_m.group(1)

        remote_host = ""
        remote_port = ""
        m = re.search(r"System Name:\s*(\S+)", block)
        if m:
            remote_host = m.group(1)
        m = re.search(r"Port id:\s*(\S+)", block)
        if m:
            remote_port = m.group(1)

        if remote_host and remote_port:
            neighbors.setdefault(local_intf, []).append({
                "hostname": remote_host,
                "port": remote_port,
            })
            detail_entry = {
                "remote_system_name": remote_host,
                "remote_port_id": remote_port,
                "remote_system_description": "",
                "remote_chassis_id": "",
                "remote_port_description": "",
            }
            m = re.search(r"System Description:\s*(.+?)(?:\n\n|\Z)", block, re.DOTALL)
            if m:
                detail_entry["remote_system_description"] = m.group(1).strip()
            m = re.search(r"Chassis id:\s*(\S+)", block)
            if m:
                detail_entry["remote_chassis_id"] = m.group(1)

            details.setdefault(local_intf, []).append(detail_entry)

    return neighbors, details


# ── Save raw data ────────────────────────────────────────────────────

def save_raw_data(hostname: str, napalm_data: dict, output_dir: str = "/tmp/netbox_discovery"):
    """Optionally save collected raw data to JSON for debugging."""
    path = Path(output_dir)
    path.mkdir(parents=True, exist_ok=True)
    filepath = path / f"{hostname}_napalm_raw.json"
    filepath.write_text(json.dumps(napalm_data, indent=2, default=str))
    logger.info(f"[{hostname}] Raw data saved to {filepath}")

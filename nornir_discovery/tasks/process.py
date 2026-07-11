"""
process.py - Process and normalize collected NAPALM data for NetBox.
Equivalent to: roles/autonetops_discovery_to_netbox/tasks/process_data.yml
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from helpers import (
    determine_device_type,
    enhance_lldp_with_details,
    extract_interface_type,
    extract_vendor_from_os,
    is_management_interface,
    is_virtual_interface,
    normalize_interface_name,
    normalize_mac_address,
    should_include_interface,
)

logger = logging.getLogger("discovery.process")


@dataclass
class DiscoveredDevice:
    hostname: str = ""
    model: str = "Unknown"
    serial_number: str = ""
    os_version: str = ""
    uptime: int = 0
    vendor: str = ""
    fqdn: str = ""
    device_type: str = "unknown"


@dataclass
class DiscoveredInterface:
    name: str = ""
    original_name: str = ""
    description: str = ""
    enabled: bool = True
    mac_address: str | None = None
    mtu: int | None = None
    speed: int | None = None
    type: str = "other"
    is_virtual: bool = False
    is_management: bool = False
    admin_status: str = "up"
    oper_status: str = "up"
    parent: str | None = None


@dataclass
class DiscoveredIP:
    address: str = ""           # e.g. "10.0.0.1/24"
    interface: str = ""         # normalized interface name
    ip_version: str = "ipv4"
    prefix_length: int = 32
    role: str = ""
    is_management: bool = False


@dataclass
class DiscoveredLLDPNeighbor:
    local_interface: str = ""
    remote_hostname: str = ""
    remote_interface: str = ""
    remote_system_name: str = ""
    remote_system_description: str = ""
    remote_chassis_id: str = ""
    remote_port_id: str = ""
    remote_port_description: str = ""


@dataclass
class ProcessedData:
    device: DiscoveredDevice = field(default_factory=DiscoveredDevice)
    interfaces: list[DiscoveredInterface] = field(default_factory=list)
    ip_addresses: list[DiscoveredIP] = field(default_factory=list)
    lldp_neighbors: list[DiscoveredLLDPNeighbor] = field(default_factory=list)
    primary_ipv4: str | None = None      # e.g. "10.0.0.1/24"
    netbox_device_name: str = ""
    platform: str = ""
    login_ip: str | None = None          # address used to reach the device


def process_napalm_data(
    napalm_data: dict[str, Any],
    platform: str,
    interface_filters: dict,
    device_type_mapping: dict,
    exclude_disabled: bool = True,
    login_ip: str | None = None,
) -> ProcessedData:
    """
    Full processing pipeline matching process_data.yml.
    Takes raw NAPALM output and returns structured ProcessedData.
    """
    result = ProcessedData(platform=platform, login_ip=login_ip)

    napalm_facts = napalm_data.get("facts", {})
    napalm_interfaces = napalm_data.get("interfaces", {})
    napalm_interfaces_ip = napalm_data.get("interfaces_ip", {})
    napalm_lldp = napalm_data.get("lldp_neighbors", {})
    napalm_lldp_detail = napalm_data.get("lldp_neighbors_detail", {})

    # ── 1. Extract device information ────────────────────────────────
    vendor = napalm_facts.get("vendor", "") or extract_vendor_from_os(platform)
    hostname = (napalm_facts.get("hostname", "") or "").upper()
    model = napalm_facts.get("model", "Unknown")

    result.device = DiscoveredDevice(
        hostname=hostname,
        model=model,
        serial_number=napalm_facts.get("serial_number", ""),
        os_version=napalm_facts.get("os_version", "Unknown"),
        uptime=napalm_facts.get("uptime", 0),
        vendor=vendor,
        fqdn=(napalm_facts.get("fqdn", hostname) or hostname).upper(),
    )

    # ── 2. Determine device type from model ──────────────────────────
    vendor_key = vendor.lower() if vendor else "unknown"
    result.device.device_type = determine_device_type(
        model, vendor_key, device_type_mapping
    )
    result.netbox_device_name = hostname

    logger.debug(f"Model: {model} | Mapped Device Type: {result.device.device_type}")

    # ── 3. Process interfaces ────────────────────────────────────────
    for name, data in napalm_interfaces.items():
        normalized = normalize_interface_name(name)

        if not should_include_interface(normalized, interface_filters):
            continue
        if exclude_disabled and not data.get("is_enabled", True):
            continue

        intf = DiscoveredInterface(
            name=normalized,
            original_name=name,
            description=data.get("description", ""),
            enabled=data.get("is_enabled", True),
            mac_address=normalize_mac_address(data.get("mac_address", "")),
            mtu=data.get("mtu", 0) or None,
            speed=data.get("speed", 0) or None,
            type=extract_interface_type(normalized),
            is_virtual=is_virtual_interface(normalized),
            is_management=is_management_interface(normalized),
            admin_status="up" if data.get("is_enabled", True) else "down",
            oper_status="up" if data.get("is_up", False) else "down",
        )

        # Sub-interface parent detection
        if "." in normalized:
            intf.parent = normalized.split(".")[0]

        result.interfaces.append(intf)

    # ── 4. Process IP addresses ──────────────────────────────────────
    for name, ip_data in (napalm_interfaces_ip or {}).items():
        normalized = normalize_interface_name(name)
        if not should_include_interface(normalized, interface_filters):
            continue

        for ip_version in ("ipv4", "ipv6"):
            for ip_addr, ip_info in (ip_data.get(ip_version) or {}).items():
                prefix_len = ip_info.get("prefix_length", 32 if ip_version == "ipv4" else 128)
                result.ip_addresses.append(DiscoveredIP(
                    address=f"{ip_addr}/{prefix_len}",
                    interface=normalized,
                    ip_version=ip_version,
                    prefix_length=prefix_len,
                    role="loopback" if "loopback" in normalized.lower() else "",
                    is_management=is_management_interface(normalized),
                ))

    # ── 5. Find management IP → set primary_ipv4 ────────────────────
    mgmt_interface_names = [
        intf.name for intf in result.interfaces
        if intf.is_management
    ]
    for ip in result.ip_addresses:
        if ip.interface in mgmt_interface_names and ip.ip_version == "ipv4":
            result.primary_ipv4 = ip.address
            break  # first management IPv4 wins

    # No management interface found: fall back to the address we logged in
    # with, so the device still gets a reachable primary IP in NetBox.
    if not result.primary_ipv4 and login_ip:
        for ip in result.ip_addresses:
            if ip.ip_version == "ipv4" and ip.address.split("/")[0] == login_ip:
                result.primary_ipv4 = ip.address
                logger.info(
                    f"[{hostname}] No management interface IPv4 found; "
                    f"using login IP {ip.address} as primary"
                )
                break

    # ── 6. Process LLDP neighbors ────────────────────────────────────
    for local_intf, neighbors in (napalm_lldp or {}).items():
        for neighbor in neighbors:
            nh = (neighbor.get("hostname") or "").split(".")[0].upper()
            np = normalize_interface_name(neighbor.get("port", ""))
            if not nh or not np:
                continue
            result.lldp_neighbors.append(DiscoveredLLDPNeighbor(
                local_interface=normalize_interface_name(local_intf),
                remote_hostname=nh,
                remote_interface=np,
                remote_system_name=nh,
            ))

    # Enhance with LLDP detail data
    if napalm_lldp_detail and result.lldp_neighbors:
        enhanced = enhance_lldp_with_details(napalm_lldp, napalm_lldp_detail)
        detail_map = {
            (e["local_interface"], e["remote_hostname"]): e for e in enhanced
        }
        for n in result.lldp_neighbors:
            key = (n.local_interface, n.remote_hostname)
            if key in detail_map:
                d = detail_map[key]
                n.remote_system_description = d.get("remote_system_description", "")
                n.remote_chassis_id = d.get("remote_chassis_id", "")
                n.remote_port_id = d.get("remote_port_id", "")
                n.remote_port_description = d.get("remote_port_description", "")

    # ── 7. Filter invalid entries ────────────────────────────────────
    result.interfaces = [i for i in result.interfaces if i.name]
    result.ip_addresses = [ip for ip in result.ip_addresses if ip.address and ip.interface]
    result.lldp_neighbors = [n for n in result.lldp_neighbors if n.remote_hostname and n.remote_interface]

    # ── Summary ──────────────────────────────────────────────────────
    physical = sum(1 for i in result.interfaces if not i.is_virtual)
    virtual = sum(1 for i in result.interfaces if i.is_virtual)
    ips_with_intf = len(set(ip.interface for ip in result.ip_addresses))
    logger.info(
        f"[{hostname}] Processed: "
        f"{len(result.interfaces)} interfaces ({physical} physical, {virtual} virtual), "
        f"{len(result.ip_addresses)} IPs ({ips_with_intf} interfaces with IPs), "
        f"{len(result.lldp_neighbors)} LLDP neighbors, "
        f"device_type={result.device.device_type}"
    )

    return result

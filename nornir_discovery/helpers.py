"""
Helper utilities for network discovery - interface normalization, device type mapping, etc.
Ported from the Ansible filter_plugins/netbox_discovery_filters.py
"""

from __future__ import annotations

import re

CANONICAL_INTERFACE_MAP = {
    "mgmt": "Management",
    "mgt": "Management",
    "eth": "Ethernet",
    "et": "Ethernet",
    "fa": "FastEthernet",
    "ge": "GigabitEthernet",
    "gi": "GigabitEthernet",
    "te": "TenGigabitEthernet",
    "xe": "TenGigabitEthernet",
    "tw": "TwentyFiveGigE",
    "fo": "FortyGigabitEthernet",
    "hu": "HundredGigabitEthernet",
    "po": "Port-channel",
    "port-channel": "Port-channel",
    "portchannel": "Port-channel",
    "pc": "Port-channel",
    "lo": "Loopback",
    "vl": "Vlan",
    "vlan": "Vlan",
    "tun": "Tunnel",
    "tu": "Tunnel",
    "br": "Bridge",
}


def normalize_interface_name(interface_name: str) -> str:
    if not interface_name:
        return interface_name

    original = interface_name.strip()

    patterns = []
    for abbr, canonical in CANONICAL_INTERFACE_MAP.items():
        pattern = rf"(^|[^a-zA-Z]){re.escape(abbr)}([^a-zA-Z]|$)"
        patterns.append((pattern, canonical))

    patterns.sort(key=lambda x: len(x[0]), reverse=True)

    result = original
    for pattern, replacement in patterns:
        def repl(match, _replacement=replacement):
            return match.group(1) + _replacement + match.group(2)

        new_result = re.sub(pattern, repl, result, count=1, flags=re.IGNORECASE)
        if new_result != result:
            result = new_result
            break

    return result.capitalize()


def determine_device_type(model: str, network_os: str, device_type_mapping: dict) -> str:
    vendor_mapping = device_type_mapping.get(network_os.lower(), {})
    default_type = vendor_mapping.get("default", "unknown")

    for pattern_config in vendor_mapping.get("patterns", []):
        if re.search(pattern_config["regex"], model, re.IGNORECASE):
            return pattern_config["type"]

    return default_type


def extract_interface_type(interface_name: str) -> str:
    if not interface_name:
        return "other"

    ifl = interface_name.lower()

    if "." in ifl:
        return "virtual"
    elif any(p in ifl for p in ["gigabit", "gi"]):
        return "1000base-t"
    elif any(p in ifl for p in ["tengigabit", "te"]):
        return "10gbase-t"
    elif any(p in ifl for p in ["fast", "fa"]):
        return "100base-tx"
    elif any(p in ifl for p in ["ethernet", "eth"]):
        return "1000base-t"
    elif any(p in ifl for p in ["loopback", "lo"]):
        return "virtual"
    elif any(p in ifl for p in ["vlan", "vl"]):
        return "virtual"
    elif any(p in ifl for p in ["tunnel", "tu"]):
        return "virtual"
    elif any(p in ifl for p in ["management", "mgmt"]):
        return "1000base-t"

    return "other"


def is_virtual_interface(interface_name: str) -> bool:
    if not interface_name:
        return False
    if "." in interface_name:
        return True
    virtual_patterns = [
        r"^loopback", r"^vlan", r"^tunnel", r"^nve", r"^vxlan", r"^bridge", r"^null"
    ]
    return any(re.match(p, interface_name, re.IGNORECASE) for p in virtual_patterns)


def is_management_interface(interface_name: str) -> bool:
    if not interface_name:
        return False
    management_patterns = [
        r"^Management", r"^management", r"^mgmt", r"^mgt",
        r"^ma\d+", r"^fxp\d+", r"^em\d+",
    ]
    return any(re.match(p, interface_name) for p in management_patterns)


def should_include_interface(interface_name: str, interface_filters: dict) -> bool:
    if not interface_name:
        return False

    for pattern in interface_filters.get("exclude_patterns", []):
        if re.match(pattern, interface_name, re.IGNORECASE):
            return False

    include_patterns = interface_filters.get("include_patterns", [])
    if include_patterns:
        if not any(re.match(p, interface_name, re.IGNORECASE) for p in include_patterns):
            return False

    return True


def normalize_mac_address(mac_address: str) -> str | None:
    if not mac_address:
        return None

    mac_clean = re.sub(r"[:\-\.]", "", mac_address.lower())
    if not re.match(r"^[0-9a-f]{12}$", mac_clean):
        return None

    return ":".join(mac_clean[i : i + 2] for i in range(0, 12, 2))


def enhance_lldp_with_details(lldp_neighbors: dict, lldp_details: dict) -> list[dict]:
    if not lldp_neighbors or not lldp_details:
        return []

    enhanced = []
    for local_intf, neighbors in lldp_neighbors.items():
        for neighbor in neighbors:
            entry = {
                "local_interface": local_intf,
                "remote_hostname": neighbor.get("hostname", "").upper().split(".")[0],
                "remote_port": normalize_interface_name(neighbor.get("port", "")),
            }
            if local_intf in lldp_details and lldp_details[local_intf]:
                detail = lldp_details[local_intf][0]
                entry.update({
                    "remote_system_description": detail.get("remote_system_description", ""),
                    "remote_chassis_id": detail.get("remote_chassis_id", ""),
                    "remote_port_id": detail.get("remote_port_id", ""),
                    "remote_port_description": detail.get("remote_port_description", ""),
                })
            enhanced.append(entry)

    return enhanced


def extract_vendor_from_os(network_os: str) -> str:
    """Map network_os/platform to vendor name."""
    os_lower = network_os.lower()
    if "ios" in os_lower or "nxos" in os_lower:
        return "Cisco"
    elif "eos" in os_lower:
        return "Arista"
    elif "junos" in os_lower:
        return "Juniper"
    elif "srl" in os_lower:
        return "Nokia"
    return "Unknown"


def process_interfaces(napalm_interfaces: dict, napalm_interfaces_ip: dict,
                       interface_filters: dict, exclude_disabled: bool = True) -> tuple[list[dict], list[dict]]:
    """
    Process raw NAPALM interface data into structured lists for NetBox.
    Returns (interfaces, ip_addresses).
    """
    interfaces = []
    ip_addresses = []

    for name, data in napalm_interfaces.items():
        normalized_name = normalize_interface_name(name)

        if not should_include_interface(normalized_name, interface_filters):
            continue
        if exclude_disabled and not data.get("is_enabled", True):
            continue

        intf = {
            "name": normalized_name,
            "original_name": name,
            "type": extract_interface_type(normalized_name),
            "enabled": data.get("is_enabled", True),
            "mtu": data.get("mtu", 0) or None,
            "mac_address": normalize_mac_address(data.get("mac_address", "")),
            "description": data.get("description", ""),
            "speed": data.get("speed", 0) or None,
            "is_virtual": is_virtual_interface(normalized_name),
            "is_management": is_management_interface(normalized_name),
        }

        # Detect sub-interface parent
        if "." in normalized_name:
            intf["parent"] = normalized_name.split(".")[0]

        interfaces.append(intf)

    # Process IP addresses
    for name, families in (napalm_interfaces_ip or {}).items():
        normalized_name = normalize_interface_name(name)
        for family, addrs in families.items():
            for addr, info in addrs.items():
                prefix_length = info.get("prefix_length", 32 if family == "ipv4" else 128)
                ip_addresses.append({
                    "address": f"{addr}/{prefix_length}",
                    "interface": normalized_name,
                    "family": family,
                    "role": "loopback" if is_virtual_interface(normalized_name) and "loopback" in normalized_name.lower() else "",
                    "is_management": is_management_interface(normalized_name),
                })

    return interfaces, ip_addresses

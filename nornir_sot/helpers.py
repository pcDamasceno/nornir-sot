"""
Helper utilities for network discovery - interface normalization, device type mapping, etc.

Single source of truth for how a device is represented in NetBox: every task in
the pipeline normalizes through these functions, so a name, MAC or device type
looks the same no matter which collector produced it.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sys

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


# Longest abbreviation first, so "port-channel" wins over "po". Compiled once:
# this runs several times for every interface and address of every device.
_INTERFACE_PATTERNS = sorted(
    (
        (re.compile(rf"(^|[^a-zA-Z]){re.escape(abbr)}([^a-zA-Z]|$)", re.IGNORECASE), canonical)
        for abbr, canonical in CANONICAL_INTERFACE_MAP.items()
    ),
    key=lambda item: len(item[0].pattern),
    reverse=True,
)


def normalize_interface_name(interface_name: str) -> str:
    if not interface_name:
        return interface_name

    result = interface_name.strip()
    for pattern, canonical in _INTERFACE_PATTERNS:
        new_result = pattern.sub(lambda m, c=canonical: m.group(1) + c + m.group(2), result, count=1)
        if new_result != result:
            result = new_result
            break

    # No .capitalize() here: it would lowercase everything past the first
    # character and undo the canonical casing this function just applied
    # ("TenGigabitEthernet0/1" -> "Tengigabitethernet0/1"). Names that match no
    # abbreviation are already the device's own spelling and are left alone.
    return result


# Values a device reports when it is not actually telling us its model.
_UNIDENTIFIED_MODELS = {"", "unknown", "none", "n/a", "null"}


def determine_device_type(model: str, network_os: str, device_type_mapping: dict) -> str:
    """
    Resolve the NetBox device type for a discovered device, in order:

      1. A curated pattern from device_type_mapping, so a site can pin an exact
         NetBox device-type slug it already maintains.
      2. The model the device reported. Anything the device actually identified
         is worth creating in NetBox as itself -- collapsing an ISR4331 and a
         Nexus 9000 into "cisco-generic" throws away the one fact we went and
         asked the device for.
      3. Only when the device told us nothing usable, the vendor default.
    """
    vendor_mapping = device_type_mapping.get((network_os or "").lower(), {})

    for pattern_config in vendor_mapping.get("patterns", []):
        if re.search(pattern_config["regex"], model or "", re.IGNORECASE):
            return pattern_config["type"]

    if (model or "").strip().lower() not in _UNIDENTIFIED_MODELS:
        return model.strip()

    return vendor_mapping.get("default", "unknown")


# Canonical interface-name prefix → NetBox interface type slug.
#
# Anchored prefixes, not substring tests: "TenGigabitEthernet0/1" contains the
# substring "gigabit", so an unanchored check types every 10/40/100G port as
# 1000base-t and never reaches its own branch.
#
# The media guesses here assume copper; if your 10G ports are SFP+ rather than
# RJ45, change "10gbase-t" to "10gbase-x-sfpp". A name alone cannot tell us.
_INTERFACE_TYPE_PATTERNS: list[tuple[str, str]] = [
    (r"(?:Port-channel|Bundle-Ether|ae\d|Eth-Trunk|lag\d)", "lag"),
    (r"(?:Loopback|Vlan|Tunnel|Nve|Vxlan|Bridge|Null|irb)", "virtual"),
    # Junos tunnel and service PICs (GRE, IP-IP, logical tunnel, VPLS, secure
    # tunnel) and its virtual-chassis management port.
    (r"(?:gr-|ip-|lt-|vt-|st\d|vme(?:\.|$))", "virtual"),
    (r"(?:Management|Mgmt|Mgt|Ma\d|Fxp\d|Em\d|MEth\d|Me\d)", "1000base-t"),
    # Junos et- (canonical "Ethernet-0/0/2") is 40, 100 or 400G: the name does
    # not say which, so it is not the 1-gig "Ethernet" below.
    (r"Ethernet-\d", "other"),
    # Huawei names a port by its speed: GE1/0/1, 10GE1/0/1, 100GE1/0/1.
    (r"400GE\d", "400gbase-x-qsfpdd"),
    (r"100GE\d", "100gbase-x-qsfp28"),
    (r"40GE\d", "40gbase-x-qsfpp"),
    (r"25GE\d", "25gbase-x-sfp28"),
    (r"10GE\d", "10gbase-x-sfpp"),
    (r"GE\d", "1000base-t"),
    (r"FourHundredGig(?:E|abitEthernet)", "400gbase-x-qsfpdd"),
    (r"HundredGig(?:E|abitEthernet)", "100gbase-x-qsfp28"),
    (r"FortyGig(?:E|abitEthernet)", "40gbase-x-qsfpp"),
    (r"TwentyFiveGig(?:E|abitEthernet)", "25gbase-x-sfp28"),
    (r"TenGig(?:E|abitEthernet)", "10gbase-t"),
    (r"FiveGigabitEthernet", "5gbase-t"),
    (r"TwoGigabitEthernet", "2.5gbase-t"),
    (r"GigabitEthernet", "1000base-t"),
    (r"FastEthernet", "100base-tx"),
    (r"Ethernet", "1000base-t"),
]


def extract_interface_type(interface_name: str) -> str:
    """
    Map a *canonical* interface name (as returned by normalize_interface_name)
    to a NetBox interface type slug.
    """
    if not interface_name:
        return "other"

    # A dot means a sub-interface regardless of the parent's media.
    if "." in interface_name:
        return "virtual"

    for pattern, netbox_type in _INTERFACE_TYPE_PATTERNS:
        if re.match(pattern, interface_name, re.IGNORECASE):
            return netbox_type

    return "other"


def is_virtual_interface(interface_name: str) -> bool:
    if not interface_name:
        return False
    if "." in interface_name:
        return True
    virtual_patterns = [
        r"^loopback", r"^vlan", r"^tunnel", r"^nve", r"^vxlan", r"^bridge", r"^null",
        r"^nvi\d",  # Cisco NAT virtual interface
        # LAGs: logical bundles, the same family extract_interface_type calls "lag"
        r"^port-channel", r"^bundle-ether", r"^ae\d", r"^eth-trunk", r"^lag\d",
    ]
    return any(re.match(p, interface_name, re.IGNORECASE) for p in virtual_patterns)


def is_management_interface(interface_name: str) -> bool:
    if not interface_name:
        return False
    # Matched case-insensitively: IOS-XR spells it "MgmtEth0/RP0/CPU0/0", which
    # a case-sensitive "^mgmt" misses. Getting this wrong costs the device its
    # primary IP and invents LLDP cables across the OOB network.
    management_patterns = [
        r"management", r"mgmt", r"mgt", r"ma\d+", r"fxp\d+", r"em\d+", r"meth\d+",  # Huawei MEth0/0/1
        r"me\d+", r"vme(?:\.|$)",  # Junos EX/QFX: me0, and vme on a virtual chassis
    ]
    return any(re.match(p, interface_name, re.IGNORECASE) for p in management_patterns)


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
    # Checked first: "panos" would otherwise have to be kept clear of every
    # substring test below as they grow.
    if "palo" in os_lower or "panos" in os_lower:
        return "Palo Alto Networks"
    if "f5" in os_lower or "tmos" in os_lower or "bigip" in os_lower:
        return "F5 Networks"
    if "ios" in os_lower or "nxos" in os_lower:
        return "Cisco"
    elif "eos" in os_lower:
        return "Arista"
    elif "junos" in os_lower:
        return "Juniper"
    elif "srl" in os_lower:
        return "Nokia"
    elif "aoscx" in os_lower or "aruba" in os_lower:
        return "Aruba"
    elif "huawei" in os_lower or "vrp" in os_lower:
        return "Huawei"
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


# ── Console color ────────────────────────────────────────────────────

ANSI = {"green": "32", "yellow": "33", "red": "31", "cyan": "36", "bold": "1", "dim": "2"}


def use_color(stream=sys.stdout) -> bool:
    """Color only on a terminal, and never when NO_COLOR is set (no-color.org)."""
    return stream.isatty() and not os.environ.get("NO_COLOR")


def color(text: str, name: str, enabled: bool | None = None) -> str:
    """Wrap text in an ANSI color; plain text when color is off."""
    if enabled is None:
        enabled = use_color()
    return f"\033[{ANSI[name]}m{text}\033[0m" if enabled else text


class ColorFormatter(logging.Formatter):
    """Console formatter: level by severity, '[host]' prefixes in cyan."""

    LEVELS = {logging.DEBUG: "dim", logging.WARNING: "yellow", logging.ERROR: "red", logging.CRITICAL: "red"}
    HOST_TAG = re.compile(r"^\[([^\]]+)\]")

    def format(self, record: logging.LogRecord) -> str:
        record = logging.makeLogRecord(record.__dict__)  # the file handler must still see plain text
        name = self.LEVELS.get(record.levelno)
        if name:
            record.levelname = color(record.levelname, name, True)
        record.msg = self.HOST_TAG.sub(lambda m: color(m.group(0), "cyan", True), str(record.msg), count=1)
        return super().format(record)


class ProgressConsole(logging.StreamHandler):
    """Console handler that keeps a block of progress lines under the log, on a terminal."""

    block = ""

    def _erase(self) -> None:
        if self.block:
            up = self.block.count("\n")
            # Back to the block's first row, then clear to the end of the screen.
            self.stream.write("\r" + (f"\033[{up}A" if up else "") + "\033[J")

    def emit(self, record: logging.LogRecord) -> None:
        self._erase()  # the record takes the block's place
        super().emit(record)
        if self.block:
            self.stream.write(self.block)
            self.flush()

    def progress(self, lines: list[str]) -> None:
        """Draw the progress lines, or erase them with []. Does nothing off a terminal."""
        if not self.stream.isatty():
            return
        size = shutil.get_terminal_size()
        with self.lock:
            self._erase()
            # Cut to the screen: a wrapped or scrolled-off line could not be
            # erased. The last lines win, so the caller's total stays visible.
            rows = lines[-max(size.lines - 2, 1) :]
            self.block = "\n".join(line[: size.columns - 1] for line in rows)
            self.stream.write(self.block)
            self.flush()

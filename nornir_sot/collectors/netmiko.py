"""
collectors/netmiko.py - The Netmiko backend as a plugin.

The backend that covers the platforms the others cannot reach: Nokia SR Linux
has no NAPALM driver published at all, and Linux has no driver in either. Its
operations are registered per platform in tasks/collect_netmiko.py.

PAN-OS and BIG-IP are plugins of their own (paloalto.py, f5.py) that register
their operations for the same "netmiko" connection, so an inventory that pins
`collector: netmiko` for one of them still reaches them.
"""

from __future__ import annotations

import nornir_sot.tasks.collect_netmiko  # noqa: F401 - registers the netmiko operations
from nornir_sot.operations import OperationCollector


class NetmikoCollector(OperationCollector):
    """Collect over a plain Netmiko SSH session, parsing with ntc-templates."""

    name = "netmiko"
    description = "Netmiko SSH; the only backend for SR Linux and Linux"

    # Mirrors the operations registered in tasks/collect_netmiko.py. Adding a
    # platform there means adding it here, or a host on it will not be matched
    # automatically -- the run still works if the inventory pins the collector,
    # which is why the two lists are allowed to be written by hand.
    platforms = ("srlinux", "linux", "ios", "eos", "nxos", "iosxr")

"""
collectors/netmiko_support.py - The shared parts of collecting over Netmiko.

A vendor plugin that talks SSH needs a handful of things that are not
vendor-specific: send a command, send one and have ntc-templates parse it,
recover a hostname from the prompt, turn parsed rows into the contract's facts
and neighbour structures. Every collector in this project needed them, and the
PAN-OS and F5 plugins would otherwise have had to reach into
``tasks.collect_netmiko`` for underscore-prefixed functions -- which is exactly
the coupling the plugin system exists to remove, and exactly what a third-party
author would copy.

So they are public here. This module is a thin, stable surface over the
implementations in tasks/collect.py and tasks/collect_netmiko.py; it does not
fork them, so a fix to the parsing reaches every caller.

    from nornir_sot.collectors.netmiko_support import send, send_textfsm
"""

from __future__ import annotations

from nornir_sot.tasks.collect import (
    _convert_cdp,
    _convert_facts,
    _convert_interfaces,
    _convert_interfaces_ip,
    _convert_lldp,
)
from nornir_sot.tasks.collect_netmiko import (
    _ensure_net_textfsm,
    _prompt_hostname,
    _send,
    _send_textfsm,
)

__all__ = [
    "send",
    "send_textfsm",
    "prompt_hostname",
    "ensure_net_textfsm",
    "convert_facts",
    "convert_interfaces",
    "convert_interfaces_ip",
    "convert_lldp",
    "convert_cdp",
]


# The implementations themselves, under their public names.
send = _send  # (task, command, expect_string=None) -> raw output
send_textfsm = _send_textfsm  # same, parsed by ntc-templates: rows keyed in uppercase, [] if none
prompt_hostname = _prompt_hostname  # 'RP/0/RP0/CPU0:core-rtr01#' -> 'core-rtr01', "" if unreadable
ensure_net_textfsm = _ensure_net_textfsm  # point netmiko at ntc-templates; idempotent

# Row converters: parsed rows ("textfsm" or "genie") in the shape the contract wants.
convert_facts = _convert_facts  # (rows, parser, platform) -> fields of DeviceFacts
convert_interfaces = _convert_interfaces  # (rows, parser) -> {name: fields of InterfaceFacts}
convert_interfaces_ip = _convert_interfaces_ip  # (rows, parser) -> {name: InterfaceAddressFacts}
convert_lldp = _convert_lldp  # (rows, parser) -> (lldp_neighbors, lldp_neighbors_detail)
convert_cdp = _convert_cdp  # (rows, parser) -> the same pair, from CDP

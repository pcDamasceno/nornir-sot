"""
Tests for the Fortinet FortiGate collector plugin.

The fixtures are FortiOS 6.0 output in the exact layout a FortiGate-60D prints,
with its addresses, serial and tunnel names replaced.
"""

import pytest

from nornir_sot.collectors import fortigate
from nornir_sot.collectors.fortigate import (
    FortiGateCollector,
    _parse_interfaces,
    _parse_physical,
    _parse_policies,
    _parse_status,
    fortigate_firewall_policies,
)

STATUS = """\
Version: FortiGate-60D v6.0.17,build0528,230605 (GA)
Virus-DB: 91.00950(2023-12-07 08:37)
Serial-Number: FGT60D0000000001
BIOS version: 04000023
Hostname: FW-LAB
Operation Mode: NAT
Current virtual domain: root
Virtual domain configuration: disable
"""

INTERFACES = """\
== [ dmz ]
name: dmz   mode: static    ip: 10.10.10.1 255.255.255.0   status: up    netbios-forward: disable    type: physical   src-check: enable    mtu-override: disable
== [ wan1 ]
name: wan1   mode: static    ip: 203.0.113.36 255.255.255.240   status: up    netbios-forward: disable    type: physical   src-check: enable
== [ wan2 ]
name: wan2   mode: dhcp    ip: 0.0.0.0 0.0.0.0   status: up    netbios-forward: disable    type: physical   src-check: enable
== [ modem ]
name: modem   mode: pppoe    ip: 0.0.0.0 0.0.0.0   netbios-forward: disable    type: physical   src-check: enable
== [ internal3 ]
name: internal3   mode: static    ip: 0.0.0.0 0.0.0.0   status: down    netbios-forward: disable    type: physical   src-check: enable
== [ internal ]
name: internal   mode: static    ip: 172.16.0.1 255.255.255.0   status: up    netbios-forward: disable    type: hard-switch   src-check: enable
== [ VPN-A ]
name: VPN-A   ip: 169.254.1.1 255.255.255.255   status: up    netbios-forward: disable    type: tunnel   src-check: enable
== [ lo-demo ]
name: lo-demo   ip: 172.30.0.1 255.255.255.255   status: up    type: loopback   src-check: enable
"""

PHYSICAL = """\
== [onboard]
\t==[dmz]
\t\tmode: static
\t\tip: 10.10.10.1 255.255.255.0
\t\tipv6: ::/0
\t\tstatus: up
\t\tspeed: 1000Mbps (Duplex: full)
\t==[wan1]
\t\tmode: static
\t\tip: 203.0.113.36 255.255.255.240
\t\tstatus: up
\t\tspeed: 1000Mbps (Duplex: full)
\t==[wan2]
\t\tmode: dhcp
\t\tip: 0.0.0.0 0.0.0.0
\t\tstatus: down
\t\tspeed: n/a
\t==[modem]
\t\tmode: pppoe
\t\tstatus: down
\t\tspeed: n/a
"""


def test_claims_the_fortinet_platforms():
    assert FortiGateCollector.supports("fortigate")
    assert FortiGateCollector.supports("FortiOS")
    assert not FortiGateCollector.supports("paloalto")


def test_status_maps_to_facts():
    assert _parse_status(STATUS) == {
        "hostname": "FW-LAB",
        "vendor": "Fortinet",
        "model": "FortiGate-60D",
        "os_version": "6.0.17 build0528",
        "serial_number": "FGT60D0000000001",
        "uptime": 0,
    }


def test_unreadable_status_leaves_fields_empty():
    facts = _parse_status("command parse error before 'status'\n")
    assert facts["hostname"] == facts["model"] == facts["serial_number"] == ""


def test_physical_link_state_and_speed():
    ports = _parse_physical(PHYSICAL)
    assert ports["dmz"] == {"is_up": True, "speed": 1000}
    assert ports["wan2"] == {"is_up": False, "speed": 0}
    assert "onboard" not in ports


def test_interfaces_types_states_and_addresses():
    interfaces, interfaces_ip = _parse_interfaces(INTERFACES, _parse_physical(PHYSICAL))

    assert interfaces["dmz"]["netbox_type"] == "1000base-t"
    assert interfaces["dmz"]["is_virtual"] is False
    # Admin up, link down: inventoried as enabled but not up.
    assert interfaces["wan2"]["is_enabled"] is True and interfaces["wan2"]["is_up"] is False
    # No 'status:' printed (PPPoE modem port): enabled; the link comes from 'physical'.
    assert interfaces["modem"]["is_enabled"] is True and interfaces["modem"]["is_up"] is False
    # Admin down, and absent from the physical output.
    assert interfaces["internal3"]["is_enabled"] is False and interfaces["internal3"]["is_up"] is False
    assert interfaces["internal3"]["netbox_type"] == "other"
    assert interfaces["internal"]["netbox_type"] == "bridge"
    assert interfaces["VPN-A"]["netbox_type"] == "virtual"
    assert interfaces["lo-demo"]["is_virtual"] is True

    assert interfaces_ip["wan1"] == {"ipv4": {"203.0.113.36": {"prefix_length": 28}}}
    assert interfaces_ip["internal"] == {"ipv4": {"172.16.0.1": {"prefix_length": 24}}}
    assert interfaces_ip["VPN-A"] == {"ipv4": {"169.254.1.1": {"prefix_length": 32}}}
    # 0.0.0.0 means "no address", not an address to sync.
    assert "wan2" not in interfaces_ip and "modem" not in interfaces_ip


POLICIES = """\
config firewall policy
    edit 16
        set name "DENY-SMB-DMZ"
        set srcintf "dmz"
        set dstintf "wan1"
        set srcaddr "Subnet-DMZ"
        set dstaddr "all"
        set schedule "always"
        set service "SMB"
        set logtraffic all
    next
    edit 3
        set name "VPN-to-DMZ"
        set srcintf "ssl.root"
        set dstintf "dmz"
        set srcaddr "Pool-A" "Pool-B"
        set dstaddr "all"
        set action accept
        set status disable
        set schedule "always"
        set service "HTTP" "HTTPS"
        set logtraffic disable
        set comments "Clone of \\"VPN\\" rule"
        set nat enable
    next
end
"""


def test_policies_parse_in_listed_order_with_fortios_defaults():
    first, second = _parse_policies(POLICIES)
    # Position is the listed (evaluation) order, not the policy id.
    assert (first["id"], first["position"]) == ("16", 1)
    assert (second["id"], second["position"]) == ("3", 2)
    # No 'set action' / 'set status': FortiOS denies and keeps the rule enabled.
    assert first["action"] == "deny" and first["enabled"] is True
    assert second["action"] == "accept" and second["enabled"] is False
    assert second["l3_src"] == ["Pool-A", "Pool-B"]
    assert second["service"] == ["HTTP", "HTTPS"]
    assert second["src_zone"] == ["ssl.root"] and second["dst_zone"] == ["dmz"]
    assert second["log"] == "disable" and second["nat"] == "enable"
    assert second["comments"] == 'Clone of "VPN" rule'


def test_policy_command_error_is_not_an_empty_rulebase(monkeypatch):
    monkeypatch.setattr(fortigate, "_send", lambda task, command: "command parse error before 'policy'\n")
    with pytest.raises(RuntimeError, match="command parse error"):
        fortigate_firewall_policies(None, None)


def test_send_waits_for_the_learned_prompt_not_a_fresh_one(monkeypatch):
    sent = {}
    monkeypatch.setattr(fortigate, "send", lambda task, command, expect_string=None: sent.update(cmd=command, expect=expect_string) or "")
    conn = type("Conn", (), {"base_prompt": "FW-LAB"})()
    host = type("Host", (), {"get_connection": lambda self, name, config: conn})()
    task = type("Task", (), {"host": host, "nornir": type("N", (), {"config": None})()})()
    fortigate._send(task, "show firewall policy")
    import re
    assert re.search(sent["expect"], "...\nend\n\nFW-LAB $ ")
    assert re.search(sent["expect"], "...\nFW-LAB (root) # ")
    assert not re.search(sent["expect"], "set comments \"cost $5\"\n")

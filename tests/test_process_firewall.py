"""process_facts: collected firewall policies -> vendor-neutral rules and zones."""

from nornir_sot.schemas import CollectedFacts, DiscoveryResult
from nornir_sot.tasks.process import process_facts


def facts(policies):
    return CollectedFacts(
        facts={"hostname": "fw1"},
        interfaces={"dmz": {"is_enabled": True, "is_up": True}},
        firewall_policies=policies,
    )


def test_fortios_rules_are_normalized_and_keyed_per_device():
    result = process_facts(facts({"firewall": [
        {"id": "16", "position": 1, "action": "deny", "src_zone": ["dmz"], "dst_zone": ["wan1"],
         "l3_src": ["all"], "service": ["SMB"], "log": "all", "name": "DENY-SMB", "uuid": "e28d"},
        {"id": "3", "position": 2, "action": "accept", "enabled": False, "src_zone": ["ssl.root"],
         "dst_zone": ["dmz"], "log": "disable", "comments": "VPN users"},
    ]}), platform="fortigate", normalize_names=False)

    first, second = result.firewall_rules
    assert first.key == "FW1:firewall:16" and first.name == "DENY-SMB"
    assert first.action == "deny" and first.log is True and first.applications == ["any"]
    assert first.description == "DENY-SMB" and first.uuid == "e28d"
    assert second.action == "allow"  # FortiOS accept, in the PAN-OS vocabulary
    assert second.disabled is True and second.log is False
    assert second.description == "VPN users"
    # Every zone a rule matches on, once, in first-seen order.
    assert [z.name for z in result.zones] == ["dmz", "wan1", "ssl.root"]


def test_panos_extras_carry_applications_and_any_is_a_zone():
    result = process_facts(facts({"security": [
        {"id": "allow-dns", "position": 1, "action": "allow", "src_zone": ["trust"],
         "dst_zone": ["any"], "application": ["dns", "ping"], "log_end": "yes"},
    ]}), platform="paloalto", normalize_names=False)

    (rule,) = result.firewall_rules
    assert rule.key == "FW1:security:allow-dns"
    assert rule.applications == ["dns", "ping"] and rule.log is True
    assert rule.description == ""  # a PAN-OS rule's name is its id
    # A rule matching "any" links to an "any" zone like any other.
    assert [z.name for z in result.zones] == ["trust", "any"]


def test_no_policies_collected_means_no_rules_or_zones():
    result = process_facts(facts({}), platform="fortigate", normalize_names=False)
    assert result.firewall_rules == [] and result.zones == []
    # The archive format still round-trips with the new sections.
    assert DiscoveryResult.model_validate_json(result.model_dump_json()) == result

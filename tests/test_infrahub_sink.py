from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml
from pydantic import ValidationError

from nornir_sot.plugins import SyncContext
from nornir_sot.schemas import DiscoveryResult
from nornir_sot.sinks.infrahub import InfrahubSink, MappingConfig, Value
from nornir_sot.tasks.validate import validate_settings


def config(**changes):
    rule = {
        "name": "devices", "collection": "device", "kind": "CustomRouter",
        "identity": {"name__value": {"source": "result.device_name"}},
        "attributes": {"name": {"source": "result.device_name"}},
    }
    rule.update(changes)
    return {"rules": [rule]}


def sink(mapping=None):
    client = MagicMock()
    obj = InfrahubSink({"infrahub_branch": "test"}, client=client)
    obj.mapping = MappingConfig.model_validate(mapping or config())
    return obj


def context():
    return SyncContext(result=DiscoveryResult(device_name="R1"))


@pytest.mark.parametrize("value", [False, 0, "", None])
def test_literal_values(value):
    assert Value(value=value).resolve({}) == value


def test_bad_source_is_not_silently_ignored():
    with pytest.raises(ValueError, match="Unknown source"):
        Value(source="item.typo").resolve({"item": {}})


@pytest.mark.parametrize("value", [{}, {"source": "item.name", "value": "foo"}])
def test_ambiguous_value_rejected(value):
    with pytest.raises(ValidationError):
        Value.model_validate(value)


def test_create_uses_configured_kind_and_branch():
    obj = sink()
    obj.client.get.return_value = None
    report = obj.sync(context())
    assert report.succeeded and report.device_created
    obj.client.create.assert_called_once_with(kind="CustomRouter", branch="test", data={"name": "R1"})
    obj.client.create.return_value.save.assert_called_once()


def test_unchanged_node_is_not_written():
    obj = sink()
    node = MagicMock()
    node.name = SimpleNamespace(value="R1")
    obj.client.get.return_value = node
    assert obj.sync(context()).counters == {"devices_existing": 1}
    node.save.assert_not_called()


def test_update_only_mapped_fields():
    obj = sink()
    node = MagicMock()
    node.name = SimpleNamespace(value="old")
    obj.client.get.return_value = node
    assert obj.sync(context()).counters == {"devices_updated": 1}
    assert node.name.value == "R1"
    node.save.assert_called_once()


def test_update_disabled():
    obj = sink(config(update_existing=False))
    assert obj.sync(context()).succeeded
    obj.client.get.return_value.save.assert_not_called()


def test_empty_identity_does_not_query_or_write():
    obj = sink(config(identity={"name__value": {"value": ""}}))
    assert not obj.sync(context()).succeeded
    obj.client.get.assert_not_called()
    obj.client.create.assert_not_called()


def test_ambiguous_identity_fails_without_creation():
    obj = sink()
    obj.client.get.side_effect = ValueError("Multiple matches")
    assert not obj.sync(context()).succeeded
    obj.client.create.assert_not_called()


def test_relationship_resolves_in_selected_branch():
    obj = sink(config(relationships={"site": {"kind": "CustomSite", "filters": {"name__value": {"value": "lab"}}}}))
    obj.client.get.side_effect = [SimpleNamespace(id="site-id"), None]
    assert obj.sync(context()).succeeded
    assert obj.client.create.call_args.kwargs["data"]["site"] == "site-id"
    assert all(call.kwargs["branch"] == "test" for call in obj.client.get.call_args_list)


def test_a_related_object_is_looked_up_once_per_device():
    device = {"kind": "CustomRouter", "filters": {"name__value": {"source": "result.device_name"}}}
    obj = sink(config(
        name="interfaces", collection="interfaces", kind="CustomInterface",
        identity={"name__value": {"source": "item.name"}},
        attributes={"name": {"source": "item.name"}},
        relationships={"device": device},
    ))
    result = DiscoveryResult(device_name="R1", interfaces=[{"name": f"Ethernet{n}"} for n in range(3)])
    assert obj.sync(SyncContext(result=result)).succeeded
    kinds = [call.kwargs["kind"] for call in obj.client.get.call_args_list]
    assert kinds.count("CustomRouter") == 1 and kinds.count("CustomInterface") == 3


def test_missing_relationship_fails_without_creation():
    obj = sink(config(relationships={"site": {"kind": "CustomSite", "filters": {"name__value": {"value": "lab"}}}}))
    obj.client.get.return_value = None
    assert not obj.sync(context()).succeeded
    obj.client.create.assert_not_called()


def test_preflight_rejects_unknown_attribute(tmp_path):
    path = tmp_path / "mapping.yaml"
    path.write_text(yaml.safe_dump(config()))
    obj = InfrahubSink({"infrahub_mapping": str(path)}, client=MagicMock())
    obj.client.schema.get.return_value = SimpleNamespace(attributes=[], relationships=[])
    with pytest.raises(RuntimeError, match="unknown or read-only attribute"):
        obj.open()
    obj.client.create.assert_not_called()


def test_infrahub_does_not_require_netbox_settings():
    assert validate_settings({"sink": "infrahub"}) == []
    assert validate_settings({"sink": "infrahub", "from_netbox": True})


def test_conditions_select_concrete_interface_kinds():
    obj = sink(config(
        collection="interfaces", kind="CustomInterface",
        when={"item.is_virtual": False},
        identity={"name__value": {"source": "item.name"}},
        attributes={"name": {"source": "item.name"}},
    ))
    obj.client.get.return_value = None
    ctx = SyncContext(result=DiscoveryResult.model_validate({
        "interfaces": [{"name": "eth0"}, {"name": "lo0", "is_virtual": True}],
    }))
    report = obj.sync(ctx)
    assert report.succeeded and report.interfaces_created == 1
    assert obj.client.create.call_args.kwargs["data"] == {"name": "eth0"}


def test_failed_row_does_not_hide_successful_rows():
    obj = sink(config(
        collection="interfaces", kind="CustomInterface",
        identity={"name__value": {"source": "item.name"}},
        attributes={"name": {"source": "item.name"}},
    ))
    obj.client.get.side_effect = [RuntimeError("write target unavailable"), None]
    ctx = SyncContext(result=DiscoveryResult.model_validate({
        "interfaces": [{"name": "eth0"}, {"name": "eth1"}],
    }))
    report = obj.sync(ctx)
    assert not report.succeeded and report.interfaces_created == 1
    assert len(report.errors) == 1


def test_entry_point_registration():
    from nornir_sot.plugins.registry import sinks

    assert isinstance(sinks.create("infrahub", {}), InfrahubSink)


def test_identity_can_use_resolved_relationship_id():
    obj = sink(config(
        identity={"site__ids": {"source": "related.site"}, "name__value": {"source": "result.device_name"}},
        relationships={"site": {"kind": "CustomSite", "filters": {"name__value": {"value": "lab"}}}},
    ))
    obj.client.get.side_effect = [SimpleNamespace(id="site-id"), None]
    assert obj.sync(context()).succeeded
    assert obj.client.get.call_args.kwargs["site__ids"] == "site-id"
    assert obj.client.get.call_args.kwargs["name__value"] == "R1"


@pytest.mark.parametrize("address", ["192.0.2.1/32", "2001:db8:0:0::1/64"])
def test_sdk_ip_values_compare_canonically(address):
    import ipaddress

    obj = sink(config(attributes={"address": {"value": address}}))
    node = MagicMock()
    node.address.value = ipaddress.ip_interface(address)
    obj.client.get.return_value = node
    assert obj.sync(context()).counters == {"devices_existing": 1}
    node.save.assert_not_called()


def rule_sink():
    """A firewall-rule mapping whose zones and devices are cardinality-many."""
    zones = {"kind": "Zone", "filters": {"name__value": {"source": "item.src_zones"}}, "optional": True}
    devices = {"kind": "Firewall", "filters": {"name__value": {"source": "result.device_name"}}}
    obj = sink(config(
        name="rules", collection="firewall_rules", kind="Rule",
        identity={"name__value": {"source": "item.key"}},
        attributes={"name": {"source": "item.key"}},
        relationships={"source_zones": zones, "devices": devices},
    ))
    obj._many = {("rules", "source_zones"), ("rules", "devices")}
    return obj


def rule_result(**rule):
    return SyncContext(result=DiscoveryResult(
        device_name="FW1", firewall_rules=[{"key": "FW1:firewall:1", "id": "1", **rule}],
    ))


def test_many_relationship_looks_up_one_peer_per_list_element():
    obj = rule_sink()
    obj.client.get.side_effect = lambda kind, **f: None if kind == "Rule" else SimpleNamespace(id=f"{kind}:{f['name__value']}")
    assert obj.sync(rule_result(src_zones=["dmz", "wan1"])).succeeded
    data = obj.client.create.call_args.kwargs["data"]
    assert data["source_zones"] == ["Zone:dmz", "Zone:wan1"]
    assert data["devices"] == ["Firewall:FW1"]  # one value on a many relationship


def test_many_relationship_adds_missing_peers_and_never_removes():
    obj = rule_sink()
    existing = MagicMock()
    existing.name.value = "FW1:firewall:1"
    existing.source_zones.peer_ids = ["Zone:dmz", "Zone:other"]
    existing.devices.peer_ids = ["Firewall:FW1"]
    obj.client.get.side_effect = lambda kind, **f: existing if kind == "Rule" else SimpleNamespace(id=f"{kind}:{f['name__value']}")
    report = obj.sync(rule_result(src_zones=["dmz", "wan1"]))
    assert report.counters == {"rules_updated": 1}
    existing.source_zones.add.assert_called_once_with("Zone:wan1")
    # The node is read with its many-valued relationships loaded, so they can be edited.
    rule_lookup = next(c for c in obj.client.get.call_args_list if c.kwargs["kind"] == "Rule")
    assert rule_lookup.kwargs["include"] == ["devices", "source_zones"]
    existing.source_zones.remove.assert_not_called()
    existing.devices.add.assert_not_called()


def test_empty_optional_many_relationship_is_skipped():
    obj = rule_sink()
    obj.client.get.side_effect = lambda kind, **f: None if kind == "Rule" else SimpleNamespace(id="x")
    assert obj.sync(rule_result(src_zones=[])).succeeded
    assert "source_zones" not in obj.client.create.call_args.kwargs["data"]


def test_list_filter_on_a_cardinality_one_relationship_fails():
    obj = rule_sink()
    obj._many = {("rules", "devices")}
    obj.client.get.return_value = None
    report = obj.sync(rule_result(src_zones=["dmz"]))
    assert not report.succeeded and "cardinality-many" in report.errors[0]
    obj.client.create.assert_not_called()

"""
Collection as operations: every built-in platform has the two required ones,
and OperationCollector selects, runs and merges them the way the pipeline needs.
"""

import logging
from types import SimpleNamespace

import pytest
from nornir.core.operations import OperationRegistry

import nornir_sot.collectors  # noqa: F401 - registers the built-in operations
from nornir_sot.collectors import F5Collector, NetmikoCollector, PaloAltoCollector
from nornir_sot.operations import (
    REQUIRED,
    Facts,
    FirewallPolicies,
    Interfaces,
    InterfacesIP,
    Neighbors,
    OperationCollector,
    brief,
    implements,
)
from nornir_sot.plugins import CollectContext
from nornir_sot.schemas import CollectedFacts
from nornir_sot.tasks.validate import validate_settings

# ── A fake backend: connection "fake", platform "fakeos" ─────────────


@implements(Facts, "fake", "fakeos")
def fake_facts(task, params):
    # Also reports the management port, as PAN-OS's 'show system info' does.
    return CollectedFacts.from_napalm(
        {"facts": {"hostname": "fw1"}, "interfaces": {"mgmt": {"description": "from facts"}}}
    )


@implements(Interfaces, "fake", "fakeos")
def fake_interfaces(task, params):
    if task.host.get("break") == "interfaces":
        raise ConnectionError("channel closed")
    return CollectedFacts.from_napalm(
        {
            "interfaces": {"eth1": {}, "mgmt": {"description": "from interfaces"}},
            "interfaces_ip": {"eth1": {"ipv4": {"192.0.2.1": {"prefix_length": 24}}}},
            "complete": ["ipv4"],
        }
    )


@implements(InterfacesIP, "fake", "*")  # found through the "*" fallback
def fake_interfaces_ip(task, params):
    if task.host.get("break") == "interfaces_ip":
        raise ValueError("unparseable")
    return CollectedFacts.from_napalm(
        {
            "interfaces_ip": {"eth2": {"ipv6": {"2001:db8::1": {"prefix_length": 64}}}},
            "complete": ["ipv4", "ipv6"],
        }
    )


@implements(Neighbors, "fake", "fakeos")
def fake_neighbors(task, params):
    return CollectedFacts.from_napalm(
        {"lldp_neighbors": {"eth1": [{"hostname": "sw1", "port": "Ethernet1"}]}}
    )


class ReadTimeout(Exception):  # named as Netmiko's is
    pass


@implements(FirewallPolicies, "fake", "fakeos")
def fake_firewall_policies(task, params):
    raise ReadTimeout("Pattern not detected: '>' in output")


class FakeCollector(OperationCollector):
    name = "fake"


def ctx(settings=None, platform="fakeos", **host_data):
    host = SimpleNamespace(name="fw1-inv", platform=platform, get=host_data.get)
    return CollectContext(task=SimpleNamespace(host=host), platform=platform, settings=settings or {})


# ── The built-ins ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "connection, platforms",
    [
        ("napalm", ("*",)),
        ("scrapli", ("*",)),
        ("netmiko", NetmikoCollector.platforms),
        ("netmiko", PaloAltoCollector.platforms),
        ("netmiko", F5Collector.platforms),
    ],
)
def test_every_built_in_platform_has_the_required_operations(connection, platforms):
    for platform in platforms:
        for operation in REQUIRED:
            assert OperationRegistry.get(operation, platform, connection).task


def test_the_vendor_plugins_collect_over_netmiko():
    assert PaloAltoCollector.connection == F5Collector.connection == "netmiko"


# ── Selection ────────────────────────────────────────────────────────


def steps(context):
    return [name for _, _, name in FakeCollector().steps(context)]


def test_default_selection_follows_what_the_run_needs():
    assert steps(ctx()) == ["facts", "interfaces", "interfaces_ip", "vrfs"]
    assert "neighbors" in steps(ctx({"create_cables": True}))
    assert "neighbors" in steps(ctx({"sink": "infrahub"}))
    assert "vrfs" not in steps(ctx({"sync_vrfs": False}))


def test_explicit_selection_keeps_the_required_operations():
    assert steps(ctx({"operations": ["neighbors"]})) == ["facts", "interfaces", "neighbors"]
    assert steps(ctx({"operations": ["firewall_policies", "vlans"]}))[2:] == [
        "vlans",
        "firewall_policies",
    ]


def test_a_group_can_select_its_own_operations():
    assert steps(ctx({"operations": ["vrfs"]}, operations=[])) == ["facts", "interfaces"]


def test_unknown_operations_in_settings_are_reported():
    errors = validate_settings({"sink": "infrahub", "operations": ["facts", "routes"]})
    assert len(errors) == 1 and "routes" in errors[0]


# ── Running and merging ──────────────────────────────────────────────


def test_sections_are_merged_and_the_later_operation_wins_per_key(caplog):
    with caplog.at_level(logging.WARNING, logger="discovery.collect"):
        facts = FakeCollector().collect(ctx({"create_cables": True}))

    assert facts.facts.hostname == "fw1"
    assert facts.interfaces["mgmt"].description == "from interfaces"
    assert set(facts.interfaces) == {"mgmt", "eth1"}
    # interfaces_ip came from two operations; both survive.
    assert set(facts.interfaces_ip) == {"eth1", "eth2"}
    assert facts.interfaces_ip["eth2"].ipv6["2001:db8::1"].prefix_length == 64
    assert facts.complete == ["ipv4", "ipv6"]
    assert facts.lldp_neighbors["eth1"][0].hostname == "sw1"
    # 'vrfs' has no implementation for this platform: skipped, without a warning.
    assert not caplog.records


def test_a_failing_optional_operation_is_warned_about_and_skipped(caplog):
    with caplog.at_level(logging.WARNING, logger="discovery.collect"):
        facts = FakeCollector().collect(ctx(**{"break": "interfaces_ip"}))

    assert set(facts.interfaces_ip) == {"eth1"}
    assert facts.complete == ["ipv4"]
    assert "'interfaces_ip' skipped: ValueError: unparseable" in caplog.text
    assert facts.skipped_operations == {"interfaces_ip": "ValueError: unparseable"}


def test_a_timed_out_operation_is_named_for_the_report_and_the_device_still_collects():
    facts = FakeCollector().collect(ctx({"operations": ["firewall_policies"]}))
    assert facts.interfaces and facts.facts.hostname == "fw1"
    assert facts.skipped_operations["firewall_policies"].startswith("timed out: ReadTimeout")
    # An operation the platform has no implementation of is not reported.
    assert "vrfs" not in FakeCollector().collect(ctx()).skipped_operations


def test_a_failing_required_operation_fails_the_collection():
    with pytest.raises(RuntimeError, match="'interfaces' failed: ConnectionError: channel closed"):
        FakeCollector().collect(ctx(**{"break": "interfaces"}))


def test_a_platform_without_the_required_operations_says_what_is_registered():
    with pytest.raises(RuntimeError, match="'facts' failed.*platform 'junos'.*fakeos.fake"):
        FakeCollector().collect(ctx(platform="junos"))


def test_the_inventory_name_stands_in_for_a_missing_hostname(monkeypatch):
    monkeypatch.setattr(
        "nornir_sot.operations._implementation",
        lambda operation, platform, connection: lambda task, params: CollectedFacts(),
    )
    assert FakeCollector().collect(ctx()).facts.hostname == "fw1-inv"


# ── The whole pipeline, on a real Nornir runner ──────────────────────


def test_discover_device_streams_one_partial_per_operation():
    from nornir.core import Nornir
    from nornir.core.configuration import Config
    from nornir.core.inventory import Defaults, Groups, Host, Hosts, Inventory
    from nornir.core.task import PartialResult
    from nornir.plugins.runners import ThreadedRunner

    from nornir_sot.discovery import discover_device
    from nornir_sot.plugins import Sink
    from nornir_sot.schemas import SyncReport

    class Recording(Sink):
        name = "recording"
        synced: list = []

        def sync(self, ctx):
            self.synced.append(ctx.result)
            return SyncReport(sink=self.name)

    hosts = {n: Host(name=n, hostname="192.0.2.9", platform="fakeos") for n in ("fw1", "fw2")}
    nr = Nornir(
        inventory=Inventory(hosts=Hosts(hosts), groups=Groups(), defaults=Defaults()),
        runner=ThreadedRunner(num_workers=2),
        config=Config(),
    )
    settings = {"collector": "fake", "operations": ["interfaces_ip"], "sink": "recording"}
    sink = Recording(settings)

    with nr.stream(
        task=lambda task: discover_device(task, settings, sink, {"fake": FakeCollector()}),
        name="discover_device",
    ) as stream:
        events = list(stream)
        results = stream.result()

    assert not results.failed
    assert sorted(len(data.interfaces) for data in sink.synced) == [2, 2]
    fw1 = [(e.result, e.progress) for e in events if isinstance(e, PartialResult) and e.host.name == "fw1"]
    assert fw1 == [
        ("facts", 0.0), ("interfaces", 0.2), ("interfaces_ip", 0.4), ("process", 0.6), ("sync", 0.8),
    ]


def test_a_sink_error_fails_only_that_device_with_a_one_line_reason():
    from nornir.core import Nornir
    from nornir.core.configuration import Config
    from nornir.core.inventory import Defaults, Groups, Host, Hosts, Inventory
    from nornir.plugins.runners import SerialRunner

    from nornir_sot.discovery import _failure_reason, discover_device
    from nornir_sot.plugins import Sink

    class Refusing(Sink):
        name = "refusing"

        def sync(self, ctx):
            raise RuntimeError("NetBox refused to create manufacturer 'Huawei'")

    nr = Nornir(
        inventory=Inventory(
            hosts=Hosts({"fw1": Host(name="fw1", hostname="192.0.2.9", platform="fakeos")}),
            groups=Groups(), defaults=Defaults(),
        ),
        runner=SerialRunner(),
        config=Config(),
    )
    settings = {"collector": "fake", "operations": ["interfaces_ip"], "sink": "refusing"}
    sink = Refusing(settings)
    results = nr.run(task=lambda task: discover_device(task, settings, sink, {"fake": FakeCollector()}))

    main = results["fw1"][0]
    assert main.failed and main.exception is None  # handled, not raised
    assert _failure_reason(main.result) == (
        "[FW1] Sync failed: RuntimeError: NetBox refused to create manufacturer 'Huawei'"
    )


# ── Console-sized errors ─────────────────────────────────────────────


class XMLCLIError(Exception):
    pass


def test_brief_drops_the_xml_request_napalm_iosxr_appends():
    xml = XMLCLIError("\nOriginal call was: <?xml version='1.0'?>\n<Get/>")
    assert brief(xml) == "XMLCLIError"
    assert brief(ValueError("boom\nsecond line")) == "ValueError: boom"


def test_console_keeps_file_only_records_and_pyiosxr_out():
    from nornir_sot.discovery import _console_filter

    def record(name, **extra):
        r = logging.LogRecord(name, logging.WARNING, "", 0, "msg", None, None)
        r.__dict__.update(extra)
        return r

    assert _console_filter(record("discovery.collect"))
    assert not _console_filter(record("discovery.collect", file_only=True))
    assert not _console_filter(record("napalm.pyIOSXR.iosxr"))

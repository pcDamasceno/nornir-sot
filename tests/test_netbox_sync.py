"""
sync_to_netbox against a stubbed pynetbox: what a re-run may delete or overwrite.
"""

from unittest.mock import MagicMock, patch

import pytest
from nornir.core.inventory import Defaults, Group
from urllib3.exceptions import ReadTimeoutError

from nornir_sot.collectors.napalm import NapalmCollector
from nornir_sot.discovery import apply_env_credentials, closes_connections
from nornir_sot.helpers import extract_interface_type
from nornir_sot.netbox_client import _HTTP_TIMEOUT, NetboxClient, _build_http_session, _Retry
from nornir_sot.plugins import CollectContext
from nornir_sot.push_config import build_parser
from nornir_sot.sinks.netbox import NetBoxSink
from nornir_sot.tasks.collect import _convert_interfaces, _convert_interfaces_ip
from nornir_sot.tasks.netbox_sync import sync_to_netbox, update_parts
from nornir_sot.tasks.process import process_napalm_data


def record(name="", **attrs):
    obj = MagicMock(**attrs)
    obj.name = name
    return obj


@pytest.fixture
def nb():
    with patch("pynetbox.api"):
        client = NetboxClient("http://netbox.test", "token")
    client.nb = MagicMock()
    client.nb.dcim.interfaces.filter.return_value = [
        record("GigabitEthernet0", id=1, description="", vrf=MagicMock(id=55)),
        record("GigabitEthernet1", id=2, description="", vrf=MagicMock(id=55)),
    ]
    return client


def set_ips(nb, *ips):
    """Answer IP queries the way NetBox would: by device, or address + interface."""

    def query(device_id=None, address=None, interface_id=None):
        return [
            ip for ip in ips
            if device_id or (ip.address == address and ip.assigned_object_id == interface_id)
        ]

    nb.nb.ipam.ip_addresses.filter.side_effect = query


def ip_record(address, interface_id, vrf_id=None):
    return MagicMock(
        address=address, assigned_object_id=interface_id,
        vrf=MagicMock(id=vrf_id) if vrf_id else None, description="R1 - GigabitEthernet0",
    )


def run(nb, ips=None, complete=(), settings=None, **extra):
    data = process_napalm_data(
        {
            "facts": {"hostname": "r1", "vendor": "Cisco", "model": "x"},
            "interfaces": {n: {"is_enabled": True} for n in ("GigabitEthernet0", "GigabitEthernet1")},
            "interfaces_ip": {
                name: {"ipv4": {a: {"prefix_length": 24} for a in addrs}}
                for name, addrs in (ips or {}).items()
            },
            "complete": list(complete),
            **extra,
        },
        "ios",
    )
    return sync_to_netbox(nb, data, {"site_name": "lab", **(settings or {})}, "t", "ios")


def test_addresses_that_were_not_read_are_kept(nb):
    ip = ip_record("10.0.0.1/24", 1)
    set_ips(nb, ip)
    run(nb)
    ip.delete.assert_not_called()


def test_only_the_family_that_was_read_is_pruned(nb):
    v4, v6 = ip_record("10.0.0.1/24", 1), ip_record("2001:db8::1/64", 1)
    set_ips(nb, v4, v6)
    report = run(nb, complete=["ipv4"])
    v4.delete.assert_called_once()
    v6.delete.assert_not_called()
    assert report.ip_addresses_deleted == 1


def test_a_part_of_update_existing_can_be_turned_off(nb):
    ip = ip_record("10.0.0.1/24", 1)
    set_ips(nb, ip)
    report = run(nb, complete=["ipv4", "vrfs"], settings={"update_existing": {"stale_ips": False, "vrfs": False}})
    ip.delete.assert_not_called()
    nb.nb.dcim.interfaces.update.assert_not_called()  # no VRF cleared either
    assert report.ip_addresses_deleted == 0


def test_update_existing_is_all_parts_or_a_mapping_of_them():
    assert set(update_parts(True).values()) == {True} and set(update_parts(False).values()) == {False}
    parts = update_parts({"comments": False})
    assert parts["comments"] is False and parts["device_type"] is True
    with pytest.raises(ValueError, match="unknown coments"):
        update_parts({"coments": False})


def test_vrf_is_cleared_only_when_vrfs_were_read(nb):
    set_ips(nb)
    run(nb)
    nb.nb.dcim.interfaces.update.assert_not_called()
    run(nb, complete=["vrfs"])
    nb.nb.dcim.interfaces.update.assert_called_once_with(
        [{"id": 1, "vrf": None}, {"id": 2, "vrf": None}]
    )


def test_existing_ip_moves_into_its_named_vrf(nb):
    ip = ip_record("10.0.0.1/24", 1, vrf_id=3)
    set_ips(nb, ip)
    vrf = record("BLUE", id=77)
    nb.nb.ipam.vrfs.filter.return_value = [vrf]
    run(
        nb, ips={"GigabitEthernet0": ["10.0.0.1"]}, complete=["vrfs"],
        network_instances={"BLUE": {"type": "L3VRF", "interfaces": {"interface": {"GigabitEthernet0": {}}}}},
    )
    ip.update.assert_called_once_with({"vrf": 77})


def test_moved_ip_is_reassigned_not_lost(nb):
    ip = ip_record("10.0.0.1/24", 1)
    set_ips(nb, ip)
    run(nb, ips={"GigabitEthernet1": ["10.0.0.1"]}, complete=["ipv4"])
    ip.update.assert_called_once_with({
        "assigned_object_type": "dcim.interface", "assigned_object_id": 2,
        "description": "R1 - GigabitEthernet1",
    })
    ip.delete.assert_not_called()
    nb.nb.ipam.ip_addresses.create.assert_not_called()


def test_failed_reassign_does_not_delete_the_ip(nb):
    ip = ip_record("10.0.0.1/24", 1)
    ip.update.side_effect = RuntimeError("503")
    set_ips(nb, ip)
    report = run(nb, ips={"GigabitEthernet1": ["10.0.0.1"]}, complete=["ipv4"])
    ip.delete.assert_not_called()
    assert not report.succeeded


def test_rediscovery_uses_the_devices_own_site_for_the_default_vrf(nb):
    set_ips(nb)
    nb.nb.dcim.devices.filter.return_value = [
        record("R1", id=9, serial="", site=record("emea", id=4))
    ]
    nb.nb.ipam.vrfs.filter.return_value = []
    data = process_napalm_data(
        {"facts": {"hostname": "r1"}, "interfaces": {"GigabitEthernet0": {"is_enabled": True}}}, "ios"
    )
    sync_to_netbox(nb, data, {"site_name": "lab", "from_netbox": True}, "t", "ios")
    assert nb.nb.ipam.vrfs.create.call_args.kwargs["name"] == "default_emea"


class TestGetDevice:
    def test_ignores_case(self, nb):
        nb.nb.dcim.devices.filter.return_value = [record("r1", id=1)]
        assert nb.get_device("R1").id == 1
        nb.nb.dcim.devices.filter.assert_called_once_with(name__ie="R1")

    def test_site_and_serial_tell_namesakes_apart(self, nb):
        a = record("SW1", id=1, serial="A", site=MagicMock(id=10))
        b = record("SW1", id=2, serial="B", site=MagicMock(id=20))
        nb.nb.dcim.devices.filter.return_value = [a, b]
        assert nb.get_device("SW1", site_id=20) is b
        assert nb.get_device("SW1", serial="A") is a
        with pytest.raises(ValueError, match="2 devices"):
            nb.get_device("SW1")

    def test_other_site_and_serial_is_another_device(self, nb):
        nb.nb.dcim.devices.filter.return_value = [
            record("SW1", id=1, serial="A", site=MagicMock(id=10))
        ]
        assert nb.get_device("SW1", site_id=20, serial="B") is None
        # Only the site was changed by hand: still the same device.
        assert nb.get_device("SW1", site_id=20, serial="A").id == 1


def test_scrapli_rows_carry_lists_or_strings():
    rows = [
        {"INTERFACE": "GigabitEthernet0", "IP_ADDRESS": ["10.0.0.1", "10.0.1.1"], "PREFIX_LENGTH": ["24", "25"]},
        {"INTERFACE": "GigabitEthernet1", "IP_ADDRESS": "10.0.2.1", "PREFIX_LENGTH": "26"},
        {"INTERFACE": "GigabitEthernet2", "IP_ADDRESS": [], "PREFIX_LENGTH": []},
    ]
    assert _convert_interfaces_ip(rows, "textfsm") == {
        "GigabitEthernet0": {"ipv4": {"10.0.0.1": {"prefix_length": 24}, "10.0.1.1": {"prefix_length": 25}}},
        "GigabitEthernet1": {"ipv4": {"10.0.2.1": {"prefix_length": 26}}},
    }


@pytest.mark.parametrize("argv", [["--filter-site"], ["--filter-site", ""], ["--netbox-branch", ""]])
def test_empty_filter_is_rejected(argv):
    with pytest.raises(SystemExit):
        build_parser().parse_args([*argv, "--filter-tag", "x", "--apply"])


def test_http_session_has_a_timeout_and_verifies_certs():
    session = _build_http_session(True, 1)
    assert session.request.keywords == {"timeout": _HTTP_TIMEOUT}
    assert session.verify is True


def test_timed_out_post_is_not_repeated():
    retry = _Retry(total=3, allowed_methods=None)
    error = ReadTimeoutError(None, "/", "slow")
    with pytest.raises(ReadTimeoutError):
        retry.increment("POST", "/", error=error)
    assert retry.increment("GET", "/", error=error).total == 2


def test_post_answered_504_is_not_repeated():
    retry = _Retry(total=3, allowed_methods=None, status_forcelist=(503, 504))
    assert not retry.is_retry("POST", 504)
    assert retry.is_retry("POST", 503)
    assert retry.is_retry("PATCH", 504)


def test_group_credentials_from_environment(monkeypatch):
    monkeypatch.setenv("DEVICE_PASSWORD", "d")
    monkeypatch.setenv("DEVICE_PASSWORD_F5", "g")
    nr = MagicMock()
    nr.inventory.defaults, nr.inventory.groups = Defaults(), {"f5": Group("f5")}
    apply_env_credentials(nr)
    assert (nr.inventory.defaults.password, nr.inventory.groups["f5"].password) == ("d", "g")


def test_genie_addresses_keep_their_ip_and_are_not_pruned(nb):
    # Genie keys an address "ip/len". Read as the address itself it was rejected
    # downstream, and the "complete" family then had every NetBox IP deleted.
    genie = {"GigabitEthernet0": {"ipv4": {"10.0.0.1/24": {"ip": "10.0.0.1", "prefix_length": "24"}}}}
    parsed = _convert_interfaces_ip(genie, "genie")
    assert parsed == {"GigabitEthernet0": {"ipv4": {"10.0.0.1": {"prefix_length": "24"}}}}
    kept = ip_record("10.0.0.1/24", 1)
    set_ips(nb, kept)
    report = run(nb, complete=["ipv4"], interfaces_ip=parsed)
    assert (report.ip_addresses_existing, report.ip_addresses_deleted) == (1, 0)
    kept.delete.assert_not_called()


def test_create_only_run_leaves_an_existing_device_alone(nb):
    settings = {
        "update_existing": False,
        "custom_fields": [{"name": "last_synced_at", "source": "sync_time"}],
    }
    device = record("R1", id=9, serial="", custom_fields={}, status=MagicMock(value="active"))
    set_ips(nb)
    nb.nb.dcim.devices.filter.return_value = [device]
    run(nb, settings=settings)
    sink = NetBoxSink(settings, client=nb)
    sink.mark_unreachable("R1")
    device.status.value = "failed"
    sink.mark_reachable("R1")
    device.update.assert_not_called()

    # The same run with updates on stamps the field and flags the device.
    run(nb, settings={**settings, "update_existing": True})
    NetBoxSink({}, client=nb).mark_reachable("R1")
    assert [call.args[0] for call in device.update.call_args_list][-2:] == [
        {"custom_fields": {"last_synced_at": "t"}}, {"status": "active"},
    ]


def test_report_separates_created_from_existing(nb):
    set_ips(nb, ip_record("10.0.0.1/24", 1))
    nb.nb.dcim.devices.filter.return_value = [record("R1", id=9, serial="")]
    nb.nb.dcim.sites.filter.return_value = [record("lab", id=3)]
    report = run(nb, ips={"GigabitEthernet0": ["10.0.0.1"], "GigabitEthernet1": ["10.0.1.1"]})
    assert not report.device_created and not report.site_created
    assert (report.interfaces_created, report.interfaces_existing) == (0, 2)
    assert (report.ip_addresses_created, report.ip_addresses_existing) == (1, 1)


def test_a_duplicate_ip_is_named_in_the_report(nb):
    set_ips(nb)
    nb.nb.ipam.ip_addresses.create.side_effect = Exception("Duplicate IP address found in VRF: 10.0.0.1/24")
    report = run(nb, ips={"GigabitEthernet0": ["10.0.0.1"]})
    assert report.succeeded and report.ip_addresses_duplicate == 1
    assert report.duplicate_ips == ["10.0.0.1/24 on GigabitEthernet0 (VRF default_lab)"]


def test_new_device_is_reported_created(nb):
    set_ips(nb)
    nb.nb.dcim.devices.filter.return_value = []
    assert run(nb).device_created


def test_ips_are_read_in_one_query(nb):
    set_ips(nb)
    run(nb, ips={"GigabitEthernet0": ["10.0.0.1", "10.0.1.1"]}, complete=["ipv4"])
    nb.nb.ipam.ip_addresses.filter.assert_called_once()


def test_long_description_is_cut_and_a_failed_bulk_update_fails_the_host(nb):
    set_ips(nb)
    nb.nb.dcim.interfaces.update.side_effect = RuntimeError("400")
    data = {"GigabitEthernet0": {"is_enabled": True, "description": "Ab" * 200}}
    report = run(nb, interfaces=data)
    assert nb.nb.dcim.interfaces.update.call_args.args[0][0]["description"] == "Ab" * 100
    assert not report.succeeded


def test_mac_becomes_an_object_on_netbox_4_2(nb):
    set_ips(nb)
    nb.nb.version = "4.2"
    nb.nb.dcim.interfaces.filter.return_value = [
        record("GigabitEthernet0", id=1, description="", mac_address=None, vrf=None)
    ]
    nb.nb.dcim.mac_addresses.filter.return_value = []
    nb.nb.dcim.mac_addresses.create.return_value = [MagicMock(id=40)]
    interfaces = {"GigabitEthernet0": {"is_enabled": True, "mac_address": "5254.0000.0001"}}
    run(nb, interfaces=interfaces)  # off by default
    nb.nb.dcim.mac_addresses.create.assert_not_called()
    run(nb, interfaces=interfaces, settings={"create_mac_addresses": True})
    nb.nb.dcim.mac_addresses.create.assert_called_once_with([{
        "mac_address": "52:54:00:00:00:01",
        "assigned_object_type": "dcim.interface", "assigned_object_id": 1,
    }])
    nb.nb.dcim.interfaces.update.assert_called_once_with([{"id": 1, "primary_mac_address": 40}])


def test_v2_tokens_use_bearer(nb):
    assert nb._auth_header() == "Token token"
    nb._token = "nbt_abc.def"
    assert nb._auth_header() == "Bearer nbt_abc.def"


@pytest.mark.parametrize("status, enabled", [
    ("up", True), ("down", True), ("down (Link not connected)", True),
    ("administratively down", False), ("down (Administratively down)", False),
])
def test_only_a_shut_port_is_disabled(status, enabled):
    rows = [{"INTERFACE": "Gi0", "LINK_STATUS": status}]
    assert _convert_interfaces(rows, "textfsm")["Gi0"]["is_enabled"] is enabled


def test_verbatim_names_keep_type_vrf_and_neighbour():
    data = process_napalm_data(
        {
            "facts": {"hostname": "j1"},
            "interfaces": {"xe-0/0/1": {"is_enabled": True}, "lo0": {"is_enabled": True}},
            "network_instances": {
                "BLUE": {"type": "L3VRF", "interfaces": {"interface": {"xe-0/0/1": {}}}}
            },
            "lldp_neighbors": {"xe-0/0/1": [{"hostname": "j2", "port": "xe-0/0/2"}]},
        },
        "junos", normalize_names=False,
    )
    xe, lo = data.interfaces
    assert (xe.name, xe.type, xe.vrf) == ("xe-0/0/1", "10gbase-t", "BLUE")
    assert (lo.name, lo.type, lo.is_virtual) == ("lo0", "virtual", True)
    neighbour = data.lldp_neighbors[0]
    assert (neighbour.local_interface, neighbour.remote_port_id) == ("xe-0/0/1", "xe-0/0/2")


def test_junos_keeps_its_ports_and_units_and_drops_its_internal_interfaces():
    interfaces = ["ge-0/0/0", "ge-0/0/0.0", "et-0/0/1", "ae0", "irb.10", "fxp0.0", "lo0.0",
                  # internal plumbing, on every Junos box
                  "lsi", "dsc", "pfe-0/0/0", "jsrv.1", "lo0.16385", "cbp0", "pp0"]
    data = process_napalm_data(
        {
            "facts": {"hostname": "mx1", "vendor": "Juniper", "model": "MX960"},
            "interfaces": {name: {"is_enabled": True} for name in interfaces},
            "interfaces_ip": {
                "ge-0/0/0.0": {"ipv4": {"10.0.0.1": {"prefix_length": 31}}},
                "fxp0.0": {"ipv4": {"192.0.2.10": {"prefix_length": 24}}},
                "lo0.16385": {"ipv4": {"128.0.0.4": {"prefix_length": 32}}},
            },
        },
        "junos", normalize_names=False,
    )
    by_name = {i.name: i for i in data.interfaces}
    assert list(by_name) == ["ge-0/0/0", "ge-0/0/0.0", "et-0/0/1", "ae0", "irb.10", "fxp0.0", "lo0.0"]
    assert (by_name["ge-0/0/0"].type, by_name["ae0"].type, by_name["ge-0/0/0.0"].type) == ("1000base-t", "lag", "virtual")
    assert by_name["fxp0.0"].is_management
    # IPs sit on the logical unit, which is kept; the internal one is not.
    assert sorted((ip.interface, ip.address) for ip in data.ip_addresses) == [
        ("fxp0.0", "192.0.2.10/24"), ("ge-0/0/0.0", "10.0.0.1/31"),
    ]


def test_another_platform_keeps_names_junos_would_drop():
    data = process_napalm_data(
        {"facts": {"hostname": "r1"}, "interfaces": {"tap": {"is_enabled": True}}}, "linux", normalize_names=False,
    )
    assert [i.name for i in data.interfaces] == ["tap"]


@pytest.mark.parametrize("name, expected", [
    ("HundredGigE1/0/1", "100gbase-x-qsfp28"), ("TenGigE0/0/0/1", "10gbase-t"),
    ("Bundle-Ether1", "lag"), ("TwoGigabitEthernet1/0/1", "2.5gbase-t"),
])
def test_interface_types(name, expected):
    assert extract_interface_type(name) == expected


@pytest.mark.parametrize("settings, calls", [
    ({}, []), ({"create_cables": True}, ["lldp", "cdp"]), ({"sink": "infrahub"}, ["lldp", "cdp"]),
])
def test_napalm_collects_neighbours_only_when_used(settings, calls):
    host = MagicMock(platform="ios")
    host.get.return_value = None
    task = MagicMock(host=host)
    getters = {"facts": {"hostname": "r"}, "interfaces": {}, "interfaces_ip": {}}
    task.run.return_value = [MagicMock(result=getters)]
    seen = []
    with (
        patch("nornir_sot.tasks.collect._collect_lldp", lambda *a: seen.append("lldp")),
        patch("nornir_sot.tasks.collect._enrich_with_cdp", lambda *a: seen.append("cdp")),
    ):
        ctx = CollectContext(task=task, platform="ios", settings={"sync_vrfs": False, **settings})
        NapalmCollector(settings).collect(ctx)
    assert seen == calls


def test_every_connection_is_closed_even_after_a_failure():
    host = MagicMock(connections={"napalm": 1, "scrapli": 2})
    host.close_connection.side_effect = OSError("already gone")

    @closes_connections
    def task_func(task):
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        task_func(MagicMock(host=host))
    assert [c.args[0] for c in host.close_connection.call_args_list] == ["napalm", "scrapli"]


def test_a_generator_task_keeps_its_connections_until_it_ends():
    host = MagicMock(connections={"napalm": 1})

    @closes_connections
    def task_func(task):
        yield "collecting"
        return "done"

    steps = task_func(MagicMock(host=host))
    assert next(steps) == "collecting"
    host.close_connection.assert_not_called()
    with pytest.raises(StopIteration) as stop:
        next(steps)
    assert stop.value.value == "done"
    host.close_connection.assert_called_once_with("napalm")

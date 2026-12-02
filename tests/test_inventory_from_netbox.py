"""
Tests for load_inventory_from_netbox: sourcing the Nornir inventory from NetBox
for a re-discovery run.

The important behaviours are that each NetBox device lands in the right platform
group (so it inherits connection options + collector), and that devices we cannot
act on -- no primary IP, or a platform with no matching inventory group -- are
skipped rather than producing a broken host.
"""

from unittest.mock import MagicMock

import pytest
from nornir.core.inventory import ConnectionOptions, Defaults, Group, Groups, Hosts

from nornir_sot.discovery import load_inventory_from_netbox


def make_nr(group_names=("ios", "eos", "srlinux")):
    """A minimal stand-in for a Nornir object: only .inventory is touched."""
    groups = Groups()
    for name in group_names:
        groups[name] = Group(name=name, platform=name)

    inventory = MagicMock()
    inventory.groups = groups
    inventory.defaults = Defaults(username="admin", password="admin")
    inventory.hosts = Hosts()

    nr = MagicMock()
    nr.inventory = inventory
    return nr


def fake_nb_device(name, platform_slug, primary_ip, site="lab"):
    device = MagicMock()
    device.name = name
    device.site = MagicMock()
    device.site.name = site.upper()
    device.site.slug = site
    device.id = 999
    device.platform = MagicMock(slug=platform_slug) if platform_slug else None
    device.primary_ip = MagicMock(address=primary_ip) if primary_ip else None
    return device


def make_nb(devices):
    nb = MagicMock()
    nb.get_devices.return_value = devices
    return nb


def test_maps_devices_to_matching_platform_groups():
    nr = make_nr()
    nb = make_nb([
        fake_nb_device("PE-EMEA-01", "eos", "172.20.20.11/24"),
        fake_nb_device("CORE-RR-01", "ios", "172.20.20.13/24"),
    ])

    load_inventory_from_netbox(nr, nb, {"site": "lab"}, {})

    hosts = nr.inventory.hosts
    assert set(hosts) == {"PE-EMEA-01", "CORE-RR-01"}
    # Reached at the NetBox primary IP, with the /prefix stripped.
    assert hosts["PE-EMEA-01"].hostname == "172.20.20.11"
    # Slotted into the matching group so it inherits its connection options.
    assert [g.name for g in hosts["PE-EMEA-01"].groups] == ["eos"]
    assert [g.name for g in hosts["CORE-RR-01"].groups] == ["ios"]
    # The device's own NetBox site, for --list-hosts.
    assert hosts["CORE-RR-01"].data == {"site": "lab"}


def test_platform_inherited_from_group():
    nr = make_nr()
    nb = make_nb([fake_nb_device("PE-EMEA-01", "eos", "172.20.20.11/24")])

    load_inventory_from_netbox(nr, nb, {}, {})

    # No platform= is set on the Host; it must resolve through the group.
    assert nr.inventory.hosts["PE-EMEA-01"].platform == "eos"


def test_skips_device_without_primary_ip():
    nr = make_nr()
    nb = make_nb([
        fake_nb_device("NO-IP", "eos", None),
        fake_nb_device("PE-EMEA-01", "eos", "172.20.20.11/24"),
    ])

    load_inventory_from_netbox(nr, nb, {}, {})

    assert set(nr.inventory.hosts) == {"PE-EMEA-01"}


def test_skips_platform_with_no_inventory_group():
    nr = make_nr()
    nb = make_nb([fake_nb_device("JUNI-01", "junos", "10.0.0.1/24")])

    load_inventory_from_netbox(nr, nb, {}, {})

    assert len(nr.inventory.hosts) == 0


def test_platform_map_override_bridges_slug_to_group():
    nr = make_nr()
    nb = make_nb([fake_nb_device("X", "cisco-ios-xe", "10.0.0.1/24")])

    load_inventory_from_netbox(
        nr, nb, {}, {"netbox_platform_map": {"cisco-ios-xe": "ios"}}
    )

    assert "X" in nr.inventory.hosts
    assert [g.name for g in nr.inventory.hosts["X"].groups] == ["ios"]


def test_a_platform_spelled_like_a_driver_finds_its_group():
    # As in groups.yaml: the ios group drives IOS-XE with these names.
    nr = make_nr(group_names=("eos",))
    nr.inventory.groups["ios"] = Group(
        name="ios",
        platform="ios",
        connection_options={
            "napalm": ConnectionOptions(platform="ios"),
            "scrapli": ConnectionOptions(platform="cisco_iosxe"),
            "netmiko": ConnectionOptions(platform="cisco_ios"),
        },
    )
    # A driver name two groups share is ambiguous, so it maps to neither.
    for name in ("a", "b"):
        nr.inventory.groups[name] = Group(name=name, connection_options={"netmiko": ConnectionOptions(platform="shared")})
    nb = make_nb([
        fake_nb_device("XE", "cisco_iosxe", "10.0.0.1/24"),
        fake_nb_device("IOS", "Cisco_IOS", "10.0.0.2/24"),
        fake_nb_device("S", "shared", "10.0.0.3/24"),
        fake_nb_device("SLUG", "Cisco-ios", "10.0.0.4/24"),  # a NetBox-style slug
    ])  # fmt: skip

    load_inventory_from_netbox(nr, nb, {}, {})

    hosts = nr.inventory.hosts
    assert [g.name for g in hosts["XE"].groups] == ["ios"]
    assert [g.name for g in hosts["IOS"].groups] == ["ios"]
    assert [g.name for g in hosts["SLUG"].groups] == ["ios"]
    # Inherited from the group: each collector gets its own driver's name.
    assert hosts["XE"].platform == "ios"
    assert hosts["XE"].get_connection_parameters("scrapli").platform == "cisco_iosxe"
    assert hosts["XE"].get_connection_parameters("netmiko").platform == "cisco_ios"
    assert "S" not in hosts


def test_static_hosts_are_replaced():
    nr = make_nr()
    # Pretend the SimpleInventory already loaded a static host.
    nr.inventory.hosts["stale-static"] = MagicMock()
    nb = make_nb([fake_nb_device("PE-EMEA-01", "eos", "172.20.20.11/24")])

    load_inventory_from_netbox(nr, nb, {}, {})

    assert "stale-static" not in nr.inventory.hosts
    assert set(nr.inventory.hosts) == {"PE-EMEA-01"}


def test_filters_forwarded_to_netbox():
    nr = make_nr()
    nb = make_nb([])

    load_inventory_from_netbox(
        nr, nb, {"site": "lab", "platform": ["eos", "ios"], "location": None}, {}
    )

    nb.get_devices.assert_called_once_with(
        site="lab", platform=["eos", "ios"], location=None
    )


# ── Other inventory sources (--from csv / database / infrahub) ───────

import sqlite3  # noqa: E402
from types import SimpleNamespace as NS  # noqa: E402

from nornir_sot.discovery import (  # noqa: E402
    load_inventory_from_csv,
    load_inventory_from_database,
    load_inventory_from_infrahub,
)


def test_csv_source_with_column_map_and_skips(tmp_path):
    path = tmp_path / "devices.csv"
    path.write_text(
        "hostname,mgmt,os\n"
        "r1,10.0.0.1/24,EOS\n"   # platform case and /prefix normalized
        "r3,10.0.0.3,junos\n"    # no inventory group → skipped
    )
    nr = make_nr()
    skipped = load_inventory_from_csv(
        nr, str(path), {"inventory_columns": {"name": "hostname", "ip": "mgmt", "platform": "os"}}
    )
    assert set(nr.inventory.hosts) == {"r1"}
    # Returned for the run's report, each with why.
    assert skipped == {"r3": "platform 'junos' → no inventory group"}
    assert nr.inventory.hosts["r1"].hostname == "10.0.0.1"
    assert nr.inventory.hosts["r1"].platform == "eos"


def test_vrp_is_huawei(tmp_path):
    from nornir_sot.discovery import add_ad_hoc_device

    path = tmp_path / "devices.csv"
    path.write_text("name,ip,platform\nce1,10.0.0.1,vrp\nce2,10.0.0.2,VRP\nce4,10.0.0.4,Huawei_VRP\n")
    nr = make_nr(("ios", "huawei"))
    assert load_inventory_from_csv(nr, str(path), {}) == {}
    assert {h.name: [g.name for g in h.groups] for h in nr.inventory.hosts.values()} == {
        "ce1": ["huawei"], "ce2": ["huawei"], "ce4": ["huawei"],
    }
    # --device-platform takes it too.
    add_ad_hoc_device(nr, "ce3", "10.0.0.3", "vrp")
    assert [g.name for g in nr.inventory.hosts["ce3"].groups] == ["huawei"]


def test_common_platform_spellings_find_their_group(tmp_path):
    spellings = {
        "Cisco IOS XE": "ios", "cisco-ios-xe": "ios", "cisco_xe": "ios", "cisco-ios": "ios",
        "Cisco IOS-XR": "iosxr", "cisco-nx-os": "nxos", "Arista EOS": "eos",
        "juniper-junos": "junos", "Nokia SR Linux": "srlinux", "PAN-OS": "paloalto",
        "palo-alto-panos": "paloalto", "F5 BIG-IP": "f5", "bigip": "f5",
        "Aruba AOS-CX": "aoscx", "huawei-vrp": "huawei",
    }  # fmt: skip
    from pathlib import Path

    import yaml

    # The shipped groups, with their connection options: those supply the driver names.
    shipped = yaml.safe_load((Path(__file__).parent.parent / "nornir_sot/inventory/groups.yaml").read_text())
    nr = make_nr(())
    for name, group in shipped.items():
        options = {
            driver: ConnectionOptions(platform=o.get("platform"))
            for driver, o in (group.get("connection_options") or {}).items()
        }
        nr.inventory.groups[name] = Group(name=name, platform=group.get("platform"), connection_options=options)

    path = tmp_path / "devices.csv"
    path.write_text("name,ip,platform\n" + "".join(f"{p},10.0.0.1,{p}\n" for p in spellings))
    assert load_inventory_from_csv(nr, str(path), {}) == {}
    assert {p: nr.inventory.hosts[p].groups[0].name for p in spellings} == spellings


def test_the_shipped_inventory_has_a_junos_group_for_napalm():
    from pathlib import Path

    import yaml

    groups = yaml.safe_load((Path(__file__).parent.parent / "nornir_sot/inventory/groups.yaml").read_text())
    junos = groups["junos"]
    assert junos["platform"] == "junos" and junos["connection_options"]["napalm"]["platform"] == "junos"


def test_csv_source_reads_a_netbox_export(tmp_path):
    path = tmp_path / "netbox.csv"
    # NetBox's export headers, a byte-order mark, Windows line ends.
    path.write_text("\ufeffName,Site,IP Address,Platform\r\nr1,DC2,10.0.0.1/24,IOS\r\n", encoding="utf-8")
    nr = make_nr()
    assert load_inventory_from_csv(nr, str(path), {}) == {}
    assert nr.inventory.hosts["r1"].hostname == "10.0.0.1"
    assert [g.name for g in nr.inventory.hosts["r1"].groups] == ["ios"]


def test_from_columns_maps_a_customer_csv(tmp_path):
    import nornir_sot.discovery as discovery

    path = tmp_path / "customer.csv"
    path.write_text("Device,Mgmt IP,OS\nr1,10.0.0.1,ios\n")
    args = discovery.build_parser().parse_args(
        ["--from", "csv", "--from-path", str(path), "--from-columns", "name=Device", "ip=Mgmt IP", "platform=OS"]
    )
    settings = {"inventory_columns": dict(args.from_columns)}
    nr = make_nr()
    load_inventory_from_csv(nr, str(path), settings)
    assert nr.inventory.hosts["r1"].hostname == "10.0.0.1"


def test_a_field_without_a_column_fails_naming_what_was_looked_for(tmp_path):
    path = tmp_path / "devices.csv"
    path.write_text("Name,IP Address,platforms\nr1,10.0.0.1,ios\n")
    with pytest.raises(ValueError) as error:
        load_inventory_from_csv(make_nr(), str(path), {})
    message = str(error.value)
    assert "• platform: looked for a column named 'platform'" in message
    assert "Columns in the file:\n  Name, IP Address, platforms" in message and "--from-columns" in message
    # A column named on purpose that is not there is named as such.
    with pytest.raises(ValueError, match="platform: looked for a column named 'OS'"):
        load_inventory_from_csv(make_nr(), str(path), {"inventory_columns": {"platform": "OS"}})


def test_a_row_with_more_values_than_the_header_is_one_to_fix(tmp_path):
    path = tmp_path / "devices.csv"
    path.write_text("name,ip,platform\nr1,10.0.0.1,ios\nr2,IOSv,10.0.0.2,ios\n")
    nr, invalid = make_nr(), {}
    load_inventory_from_csv(nr, str(path), {}, invalid)
    assert set(nr.inventory.hosts) == {"r1"}
    assert invalid == {"row 3 (r2)": "1 more value(s) than the header has columns: a missing or extra comma"}


def test_csv_source_fails_on_a_missing_or_malformed_ip(tmp_path):
    path = tmp_path / "devices.csv"
    path.write_text("name,ip,platform\nr1,10.0.0.1,ios\nr2,,ios\nr3,10.0.0.300/24,ios\n")
    with pytest.raises(ValueError) as error:
        load_inventory_from_csv(make_nr(), str(path), {})
    assert "\n  • row 3 (r2): no IP\n  • row 4 (r3): not a valid IP: '10.0.0.300/24'" in str(error.value)

    # The preview: the bad rows are listed, and the good ones still load.
    nr, invalid = make_nr(), {}
    assert load_inventory_from_csv(nr, str(path), {}, invalid) == {}
    assert set(nr.inventory.hosts) == {"r1"}
    assert invalid == {"row 3 (r2)": "no IP", "row 4 (r3)": "not a valid IP: '10.0.0.300/24'"}


def test_database_source_uses_query(tmp_path):
    path = tmp_path / "inv.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE gear (host TEXT, addr TEXT, os TEXT)")
        conn.execute("INSERT INTO gear VALUES ('r1', '10.0.0.1', 'ios')")
    nr = make_nr()
    load_inventory_from_database(
        nr, str(path),
        {"database_query": "SELECT host AS name, addr AS ip, os AS platform FROM gear"},
    )
    assert [g.name for g in nr.inventory.hosts["r1"].groups] == ["ios"]


def test_infrahub_source_follows_relationships():
    attr, rel = (lambda v: NS(value=v)), (lambda p: NS(peer=p))
    node = NS(
        name=attr("pe1"),
        primary_address=rel(NS(address=attr("10.0.0.9/32"))),
        platform=rel(NS(name=attr("srlinux"))),
    )
    unset = NS(name=attr("lonely"))  # no IP/platform relationship → skipped
    client = MagicMock()
    client.all.return_value = [node, unset]

    nr = make_nr()
    load_inventory_from_infrahub(nr, client, {"infrahub_branch": "b1"})

    client.all.assert_called_once_with(kind="DcimDevice", branch="b1", prefetch_relationships=True)
    assert set(nr.inventory.hosts) == {"pe1"}
    assert nr.inventory.hosts["pe1"].hostname == "10.0.0.9"

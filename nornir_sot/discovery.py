#!/usr/bin/env python3
"""
nornir-sot — Nornir discovery orchestrator

Runs the pipeline over every host in the inventory:
  1. validate    → tasks/validate.py     (settings + NetBox reachability)
  2. collect     → operations.py         (one operation per section, per platform)
  3. process     → tasks/process.py      (normalize into NetBox shapes)
  4. netbox sync → tasks/netbox_sync.py  (site, device, interfaces, IPs, cables)
  5. report      → tasks/report.py       (per-host and aggregate summary)

Usage:
    python discovery.py
    python discovery.py --settings settings.yaml --config config.yaml
    python discovery.py --site-name prod --debug
    python discovery.py --hosts r1 r2 --collector scrapli

    # Import a single new device without editing the inventory files:
    python discovery.py --device-name r9 --device-ip 172.20.20.19 --device-platform ios

    # Place the device in a specific site and role:
    python discovery.py --device-name r9 --device-ip 172.20.20.19 \
        --device-platform ios --site-name lab --device-role core-router

    # Re-discover devices already in NetBox (inventory sourced from NetBox, each
    # reached at its primary IP). Filter by site / location / platform / device;
    # filters combine (AND across kinds, OR within a kind) and imply --from netbox:
    python discovery.py --from netbox
    python discovery.py --filter-site emea --filter-platform eos ios
    python discovery.py --filter-device pe-emea-01 pe-emea-02
    python discovery.py --filter-location rack-a1

    # Re-discover into a NetBox branch (netbox-branching plugin) instead of main,
    # so the changes land in the branch to review and merge in NetBox afterwards.
    # The branch must already exist in NetBox:
    python discovery.py --from netbox --netbox-branch rediscovery

    # Any inventory source to any sink: read devices (name, ip, platform) from
    # Infrahub, a CSV file or a SQLite database, discover them, write to --to:
    python discovery.py --from infrahub --to netbox
    python discovery.py --from netbox --to infrahub
    python discovery.py --from csv --from-path devices.csv --to infrahub
    python discovery.py --from database --from-path inventory.db --hosts r1 r2
    python discovery.py --filter-site emea --netbox-branch rediscovery

    # Collect only some sections (facts and interfaces always run):
    python discovery.py --operations interfaces_ip vrfs

    # Also create LLDP-derived cables (off by default):
    python discovery.py --create-cables

    # Never touch devices already in NetBox (default is to re-type them):
    python discovery.py --no-update-existing

Environment overrides (take precedence over settings.yaml, useful for CI):
    NETBOX_URL, NETBOX_TOKEN, NETBOX_BRANCH, NETBOX_VALIDATE_CERTS,
    SITE_NAME, TENANT, DEVICE_ROLE, RAW_DATA_PATH,
    CREATE_CABLES, UPDATE_EXISTING, SAVE_RAW_DATA, DEBUG,
    DEVICE_USERNAME, DEVICE_PASSWORD  (login credentials for the devices)
"""

import argparse
import contextlib
import csv
import functools
import inspect
import ipaddress
import json
import logging
import os
import re
import socket
import sqlite3
import sys
import time
from collections.abc import Generator
from datetime import datetime, timezone
from pathlib import Path

# Run as a script from inside nornir_sot/, this file's own directory is on
# sys.path but the repository root is not -- so the absolute imports below
# ("from nornir_sot.x import y") only resolve in a checkout that was
# pip-installed. Add the root, so a plain clone still runs. Absolute imports are
# what a plugin in another package uses, and the pipeline has to agree with it:
# importing the same module under two names gives two copies of every schema
# class, and an isinstance check across that boundary silently fails.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yaml
from nornir import InitNornir
from nornir.core.inventory import Host, ParentGroups
from nornir.core.task import PartialResult, Result, Task
from scrapli.settings import Settings as scrapli_settings

from nornir_sot.helpers import ColorFormatter, ProgressConsole, use_color
from nornir_sot.netbox_client import NetboxClient
from nornir_sot.operations import OPERATION_NAMES, REQUIRED
from nornir_sot.plugins import (
    CollectContext,
    Collector,
    PluginNotFound,
    Sink,
    SyncContext,
    collector_for_platform,
    collectors,
    describe_plugins,
    sinks,
)
from nornir_sot.schemas import DiscoveryResult, SyncReport
from nornir_sot.secret_engines import load_secrets
from nornir_sot.sinks.infrahub import make_client as make_infrahub_client
from nornir_sot.tasks.collect import save_raw_data
from nornir_sot.tasks.netbox_sync import update_parts
from nornir_sot.tasks.process import process_facts
from nornir_sot.tasks.report import (
    log_run_timing,
    print_host_report,
    print_summary_report,
    save_report,
    save_summary_report,
)
from nornir_sot.tasks.validate import run_validation

logger = logging.getLogger("discovery")

INVENTORY_SOURCES = ("yaml", "netbox", "infrahub", "csv", "database")

# Auto-named log/report files land here (next to the script's cwd), keeping the
# working directory clean and the per-run artifacts together.
LOG_DIR = "logs"


# ── Logging & run artifacts ───────────────────────────────────

def _auto_path(kind: str, ext: str) -> str:
    """Timestamped path under LOG_DIR, e.g. logs/discovery_run_20260831_140502.log."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return os.path.join(LOG_DIR, f"discovery_{kind}_{ts}.{ext}")


# The console handler also draws the progress bar, so log lines and the bar
# never write over each other.
_console = ProgressConsole()


def _console_filter(record: logging.LogRecord) -> bool:
    """Keep full error dumps in the log file only (see collect.py's file_only)."""
    # napalm's IOS-XR driver logs every XML agent error, request and all, at
    # ERROR before raising it; collect.py reports the same error in one line.
    return not getattr(record, "file_only", False) and not record.name.startswith("napalm.pyIOSXR")


_console.addFilter(_console_filter)


def setup_logging(level: int, log_file: str | None = None) -> None:
    """
    Send logs to the console and, when log_file is given, also to that file so a
    production run leaves an on-disk record. The file is opened in append mode,
    so re-running never truncates an earlier run's log. This runs before
    InitNornir, which detects the handlers we install here and leaves them in
    place rather than configuring its own.
    """
    fmt, datefmt = "%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"
    console = _console
    if use_color(console.stream):
        console.setFormatter(ColorFormatter(fmt, datefmt))
    handlers: list[logging.Handler] = [console]
    if log_file:
        os.makedirs(os.path.dirname(log_file) or ".", exist_ok=True)
        handlers.append(logging.FileHandler(log_file, mode="a", encoding="utf-8"))
    # basicConfig sets fmt only on handlers that have no formatter yet.
    logging.basicConfig(level=level, format=fmt, datefmt=datefmt, handlers=handlers)

    # The SSH/transport libraries log per-connection detail at INFO (paramiko
    # auth banners, scrapli channel I/O and driver setup), which buries
    # discovery's own messages in a production run. Keep them at WARNING unless
    # --debug asked for that detail.
    if level > logging.DEBUG:
        # httpx: the Infrahub SDK's client logs every GraphQL request at INFO.
        for noisy in ("paramiko", "netmiko", "ncclient", "httpx"):
            logging.getLogger(noisy).setLevel(logging.WARNING)
        # scrapli logs its own parse fallbacks at WARNING: the "optional extra
        # 'genie' is not installed" banner fires on every parse (we try genie
        # before textfsm, and its message opens with a blank line, so only a
        # bare "scrapli:" shows), and "failed to parse with textfsm" fires on
        # output no template matches (e.g. IOS-XR VRFs). Neither is actionable
        # here -- discovery's own "CDP via Scrapli (…)" line and VRF counts
        # already report what landed -- so keep scrapli quiet unless it errors.
        logging.getLogger("scrapli").setLevel(logging.ERROR)
        # scrapli also raises that banner as a Python warning, which is written
        # straight to the terminal, over the progress bar.
        scrapli_settings.SUPPRESS_USER_WARNINGS = True
        # pyeapi (NAPALM's EOS transport) logs a full traceback at ERROR for every
        # socket error and then re-raises it as pyeapi ConnectionError, which
        # collect.py catches and reports in one line. Without this, a single eAPI
        # read timeout dumps two tracebacks onto the console for an error that
        # is already handled.
        logging.getLogger("pyeapi").setLevel(logging.CRITICAL)


# ── Settings ─────────────────────────────────────────────────────────

# Environment variable → settings key (string values)
ENV_SETTINGS = {
    "INFRAHUB_ADDRESS": "infrahub_address",
    "INFRAHUB_API_TOKEN": "infrahub_token",
    "INFRAHUB_BRANCH": "infrahub_branch",
    "INFRAHUB_MAPPING": "infrahub_mapping",
    "NETBOX_URL": "netbox_url",
    "NETBOX_TOKEN": "netbox_token",
    "NETBOX_BRANCH": "netbox_branch",
    "SITE_NAME": "site_name",
    "TENANT": "tenant",
    "DEVICE_ROLE": "device_role",
    "RAW_DATA_PATH": "raw_data_path",
    # Which plugin each end of the pipeline uses. Env-settable like everything
    # else so a CI job can pick them without editing settings.yaml.
    "COLLECTOR": "collector",
    "SINK": "sink",
}

# Environment variable → settings key (boolean values)
ENV_BOOL_SETTINGS = {
    "NETBOX_VALIDATE_CERTS": "netbox_validate_certs",
    "CREATE_CABLES": "create_cables",
    "UPDATE_EXISTING": "update_existing",
    "SAVE_RAW_DATA": "save_raw_data",
    "DEBUG": "debug",
}


def _env_bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


# .env sits next to this script; loaded before settings so its values feed the
# NETBOX_* overrides in load_settings. Git-ignored, so secrets stay out of VCS.
ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")


def load_settings(path: str = "settings.yaml") -> dict:
    """Load settings.yaml, then apply environment variable overrides."""
    with open(path) as f:
        settings = yaml.safe_load(f) or {}

    for env_var, key in ENV_SETTINGS.items():
        if os.environ.get(env_var):
            settings[key] = os.environ[env_var]

    for env_var, key in ENV_BOOL_SETTINGS.items():
        if os.environ.get(env_var):
            settings[key] = _env_bool(os.environ[env_var])

    # NETBOX_URL is typed by hand or pasted from a browser, so it often arrives
    # with a trailing slash (and sometimes surrounding whitespace). Normalize
    # once here, after both sources have been applied, so every consumer reads
    # the same clean base URL instead of building ".../" + "/api/".
    if settings.get("netbox_url"):
        settings["netbox_url"] = str(settings["netbox_url"]).strip().rstrip("/")

    return settings


def _non_empty(value: str) -> str:
    """argparse type: an unset shell variable must not widen a run's scope."""
    if not value.strip():
        raise argparse.ArgumentTypeError("value must not be empty")
    return value


def apply_env_credentials(nr) -> None:
    """
    Device credentials from the environment: DEVICE_USERNAME / DEVICE_PASSWORD
    replace the inventory defaults, DEVICE_USERNAME_<GROUP> (DEVICE_PASSWORD_F5)
    the credentials of one inventory group.
    """
    targets = [("", nr.inventory.defaults)] + [
        ("_" + name.upper().replace("-", "_"), group)
        for name, group in nr.inventory.groups.items()
    ]
    for suffix, target in targets:
        for field in ("username", "password"):
            value = os.environ.get(f"DEVICE_{field.upper()}{suffix}")
            if value:
                setattr(target, field, value)


# ── Ad-hoc device injection ──────────────────────────────────────────

def add_ad_hoc_device(nr, name: str, ip: str, platform_group: str) -> None:
    """
    Add a device to the Nornir inventory at runtime, without touching
    inventory/hosts.yaml. The device inherits connection options and
    credentials from the given platform group (ios/eos/iosxr/nxos/paloalto) and
    the inventory defaults.
    """
    inv = nr.inventory
    platform_group = PLATFORM_ALIASES.get(platform_key(platform_group), platform_group)
    if platform_group not in inv.groups:
        available = ", ".join(sorted(inv.groups.keys()))
        raise ValueError(
            f"Unknown platform group '{platform_group}' (available: {available})"
        )

    inv.hosts[name] = Host(
        name=name,
        hostname=ip,
        groups=ParentGroups([inv.groups[platform_group]]),
        defaults=inv.defaults,
    )
    logger.info(f"Added ad-hoc device '{name}' ({ip}, group={platform_group})")


# ── Inventory sourced from NetBox ────────────────────────────────────

def load_inventory_from_netbox(
    nr, nb: NetboxClient, filters: dict, settings: dict
) -> dict[str, str]:
    """
    Replace the Nornir inventory's hosts with devices pulled from NetBox, so a
    re-discovery runs against what NetBox already knows instead of
    inventory/hosts.yaml.

    Each device is reached at its NetBox primary IP and slotted into the
    inventory platform group (ios/eos/iosxr/nxos/srlinux/paloalto) matching its NetBox
    platform, so it inherits that group's connection options and collector
    exactly like a statically-defined host -- groups.yaml / defaults.yaml, loaded
    by InitNornir, still supply those. This is why we don't use the stock
    NetBoxInventory2 plugin: it invents platform__<slug> groups that carry none
    of that.

    Skipped, with a warning: devices with no primary IP (unreachable) and devices
    whose platform maps to no inventory group (uncollectable). `filters` go
    straight to the NetBox device API (site/location/platform/name__ie); empty
    values are ignored.
    """
    rows = []
    for dev in nb.get_devices(**filters):
        primary = getattr(dev, "primary_ip", None)
        platform = getattr(dev, "platform", None)
        rows.append({
            "name": dev.name or str(dev.id),
            "ip": primary.address if primary else None,
            "platform": getattr(platform, "slug", None) if platform else None,
            # The slug: what --filter-site takes, so a copied value works there.
            "site": getattr(getattr(dev, "site", None), "slug", None),
        })
    return replace_hosts(nr, rows, "NetBox", settings)


# Other names a platform goes by, each → its inventory group. Huawei's OS is VRP,
# which is what a source (a NetBox platform slug, a CSV) is as likely to say.
# Common spellings of a platform in NetBox/Nautobot slugs, CMDB exports and
# netutils driver names → the shipped inventory group. Keys are platform_key()
# form; the driver names a group's connection_options already list are matched by
# driver_platform_aliases() and need no entry here. platform_map overrides both.
PLATFORM_ALIASES = {
    **dict.fromkeys(("cisco", "iosxe", "ios_xe", "cisco_xe", "cisco_ios_xe"), "ios"),
    **dict.fromkeys(("ios_xr", "cisco_ios_xr"), "iosxr"),
    **dict.fromkeys(("nx_os", "cisco_nx_os"), "nxos"),
    **dict.fromkeys(("arista", "arista_eos"), "eos"),
    **dict.fromkeys(("juniper",), "junos"),
    **dict.fromkeys(("nokia", "sr_linux", "srl", "nokia_sr_linux", "nokia_srlinux"), "srlinux"),
    **dict.fromkeys(
        ("pan_os", "palo_alto", "palo_alto_panos", "palo_alto_pan_os", "paloalto_pan_os"), "paloalto"
    ),
    **dict.fromkeys(("bigip", "big_ip", "f5_bigip", "f5_big_ip", "tmos", "f5_tmos"), "f5"),
    **dict.fromkeys(("fortinet", "fortios", "fortinet_fortios"), "fortigate"),
    **dict.fromkeys(("aos_cx", "arubaos_cx", "aruba_aos_cx", "aruba_cx"), "aoscx"),
    **dict.fromkeys(("vrp", "huawei_vrp", "huawei_ce", "cloudengine", "huawei_cloudengine"), "huawei"),
}


def platform_key(platform: str) -> str:
    """'Cisco IOS-XE', 'cisco-ios-xe' and 'cisco.ios.xe' all become 'cisco_ios_xe'."""
    return re.sub(r"[\s.-]+", "_", platform.strip().lower())


def driver_platform_aliases(groups) -> dict[str, str]:
    """
    Each driver platform a group's connection options name (scrapli's
    'cisco_iosxe', netmiko's 'cisco_ios', napalm's 'nxos_ssh') → that group, so a
    source that spells a platform the way a driver does still finds its group.
    A name two groups both use is left out rather than guessed.
    """
    owners: dict[str, set[str]] = {}
    for name, group in groups.items():
        for options in (group.connection_options or {}).values():
            if options.platform:
                owners.setdefault(options.platform.lower(), set()).add(name)
    return {platform: next(iter(names)) for platform, names in owners.items() if len(names) == 1}


def replace_hosts(nr, rows, source: str, settings: dict) -> dict[str, str]:
    """
    Replace the inventory's hosts with `rows` ({name, ip, platform} dicts), each
    slotted into the inventory group named by its platform so it inherits that
    group's connection options and collector. Rows with no IP, or whose platform
    maps to no group, or a repeated name, are skipped with a warning.
    Returns the skipped devices: name → why, for the run's report.
    """
    inv = nr.inventory
    # Optional platform→group override for sources whose platform names are not
    # already inventory group names (netbox_platform_map is the older key).
    platform_map = settings.get("platform_map") or settings.get("netbox_platform_map", {})
    aliases = {**PLATFORM_ALIASES, **driver_platform_aliases(inv.groups)}

    new_hosts: dict[str, Host] = {}
    skipped: dict[str, str] = {}
    for row in rows:
        name = str(row.get("name") or "").strip()
        ip = str(row.get("ip") or "").strip().split("/")[0]
        platform = str(row.get("platform") or "").strip()
        if not name:
            skipped[str(row)] = "no name"
            continue
        if not ip:
            skipped[name] = "no IP"
            continue
        group_name = platform_map.get(platform, platform.lower())
        if group_name not in inv.groups:
            # NetBox slugs hyphenate what drivers underscore: cisco-ios is cisco_ios.
            key = platform_key(group_name)
            group_name = key if key in inv.groups else aliases.get(key, group_name)
        if not group_name or group_name not in inv.groups:
            skipped[name] = f"platform '{platform}' → no inventory group"
            continue
        if name in new_hosts:
            skipped[name] = "another device has the same name"
            continue

        new_hosts[name] = Host(
            name=name,
            hostname=ip,
            # No platform= here: it is inherited from the group, same as a
            # statically-defined host and add_ad_hoc_device.
            groups=ParentGroups([inv.groups[group_name]]),
            defaults=inv.defaults,
            # The source's site, when it has one (NetBox); shown by --list-hosts.
            data={"site": row["site"]} if row.get("site") else {},
        )

    # Swap in place so inv.hosts stays a Hosts instance (nr.filter etc. rely on
    # it); replacing static hosts entirely is the point of --from.
    inv.hosts.clear()
    inv.hosts.update(new_hosts)

    logger.info(
        f"Loaded {len(new_hosts)} device(s) from {source}"
        + (f"; skipped {len(skipped)}: " + ", ".join(f"{n} ({why})" for n, why in skipped.items()) if skipped else "")
    )
    return skipped


# Where each field of a device row comes from, per source. Override any of them
# in settings (inventory_columns for CSV/database, infrahub_inventory for Infrahub).
DEFAULT_COLUMNS = {"name": "name", "ip": "ip", "platform": "platform"}
DEFAULT_INFRAHUB_INVENTORY = {
    "kind": "DcimDevice",
    "name": "name",
    "ip": "primary_address.address",
    "platform": "platform.name",
}


def _column_key(column) -> str:
    """'IP Address' and 'ip_address' are one column: NetBox's CSV export uses the former."""
    return str(column).strip().lower().replace(" ", "_")


# The names a column is recognized by when --from-columns does not name one.
FALLBACK_COLUMNS = {"ip": ["ip_address"]}  # NetBox's export says "IP Address"


def _map_columns(records, settings: dict, header, source: str) -> list[dict]:
    """
    Each record as a {name, ip, platform} row. A field with no column in
    `header` is a mapping mistake, not a device problem: fail saying which
    names were looked for and which columns the file has.
    """
    columns = {**DEFAULT_COLUMNS, **settings.get("inventory_columns", {})}
    have = {_column_key(h) for h in header if h is not None}
    chosen: dict[str, str] = {}
    missing = []
    for field, column in columns.items():
        names = [column, *FALLBACK_COLUMNS.get(field, [])] if column == DEFAULT_COLUMNS.get(field) else [column]
        found = next((_column_key(n) for n in names if _column_key(n) in have), None)
        if found:
            chosen[field] = found
        else:
            missing.append(f"  • {field}: looked for a column named {' or '.join(repr(n) for n in names)}")
    if missing and have:
        raise ValueError(
            f"{source}\n"
            "No column found for:\n" + "\n".join(missing) + "\n"
            "(case and spaces do not matter)\n\n"
            "Columns in the file:\n"
            f"  {', '.join(h for h in header if h is not None)}\n\n"
            "To fix: pick the column for each field in the page, under 'CSV file from this computer',\n"
            "or pass --from-columns FIELD=COLUMN, e.g. platform=OS"
        )

    rows = []
    for record in records:
        extra = record.get(None)  # csv.DictReader puts values past the header here
        record = {_column_key(k): v for k, v in record.items() if k is not None}
        row = {field: record.get(column) for field, column in chosen.items()}
        if extra:
            row["extra_values"] = len(extra)
        rows.append(row)
    return rows


def check_addresses(rows: list[dict], source: str, invalid: dict | None = None) -> list[dict]:
    """
    A file source lists devices on purpose, so a row without a usable address is
    a mistake in the file: fail naming every such row, rather than skip it.
    With `invalid` (the preview), collect them there instead ("row 5 (r2)" →
    why) and return the rows that are usable, so the rest can still be shown.
    """
    bad: dict[str, str] = {}
    good = []
    for number, row in enumerate(rows, start=2):  # row 1 is the header
        ip = str(row.get("ip") or "").strip()
        if row.get("extra_values"):
            # Its values no longer line up with the header, so its IP is not its IP.
            bad[f"row {number} ({row.get('name') or 'no name'})"] = (
                f"{row['extra_values']} more value(s) than the header has columns: a missing or extra comma"
            )
            continue
        try:
            ipaddress.ip_interface(ip)  # 10.0.0.1 or 10.0.0.1/24
            good.append(row)
        except ValueError:
            bad[f"row {number} ({row.get('name') or 'no name'})"] = f"not a valid IP: '{ip}'" if ip else "no IP"
    if bad and invalid is None:
        raise ValueError(
            f"{source}\nRows without a valid IP address (10.0.0.1 or 10.0.0.1/24):\n"
            + "\n".join(f"  • {row}: {why}" for row, why in bad.items())
        )
    if invalid is not None:
        invalid.update(bad)
    return good


def load_inventory_from_csv(nr, path: str, settings: dict, invalid: dict | None = None) -> dict[str, str]:
    """Hosts from a CSV file with a header row (name, ip, platform by default)."""
    # utf-8-sig: a CSV saved by Excel starts with a byte-order mark.
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        rows = _map_columns(reader, settings, reader.fieldnames or [], path)
    rows = check_addresses(rows, path, invalid)
    return replace_hosts(nr, rows, path, settings)


def load_inventory_from_database(nr, path: str, settings: dict, invalid: dict | None = None) -> dict[str, str]:
    """Hosts from a SQLite database, read with settings' database_query."""
    # shortcut: SQLite only (stdlib); add a DB-API driver here when another engine is needed.
    query = settings.get("database_query", "SELECT name, ip, platform FROM devices")
    # mode=ro: an inventory read must never create or modify the database.
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(query)
        header = [column[0] for column in cursor.description or []]
        records = [dict(r) for r in cursor]
    rows = _map_columns(records, settings, header, path)
    rows = check_addresses(rows, path, invalid)
    return replace_hosts(nr, rows, path, settings)


def _infrahub_value(node, path: str):
    """Follow a dotted path through Infrahub relationships to an attribute value."""
    try:
        for part in path.split("."):
            node = getattr(node, part)
            node = getattr(node, "peer", node)  # relationship → related node
        return getattr(node, "value", node)
    except Exception:
        return None  # unset relationship or attribute: the row is skipped, not fatal


def load_inventory_from_infrahub(nr, client, settings: dict) -> dict[str, str]:
    """Hosts from Infrahub device nodes (kind and paths from infrahub_inventory)."""
    spec = {**DEFAULT_INFRAHUB_INVENTORY, **settings.get("infrahub_inventory", {})}
    nodes = client.all(
        kind=spec["kind"],
        branch=settings.get("infrahub_branch", "main"),
        prefetch_relationships=True,
    )
    rows = [{f: _infrahub_value(n, spec[f]) for f in DEFAULT_COLUMNS} for n in nodes]
    return replace_hosts(nr, rows, "Infrahub", settings)

# ── Per-host discovery task (runs inside Nornir) ─────────────────────

# Platforms whose own interface names are the real identifiers, stored verbatim
# rather than canonicalized into the Cisco spelling: Linux kernel names (eth0,
# ens1f0, bond0), Junos (xe-0/0/1) and SR Linux (mgmt0) names, PAN-OS names (ethernet1/1, ae1.100, loopback.1) and BIG-IP
# names (1.1, mgmt, and the VLANs) all name interfaces that no rewritten form
# would match back on the device -- "mgmt" in particular would be canonicalized
# into a "Management" port the appliance does not have. Aruba CX (1/1/1, lag1,
# vlan10, mgmt) and Huawei (GE1/0/1, Eth-Trunk1, Vlanif10) likewise: the Cisco
# rewrite would turn Eth-Trunk1 into "Ethernet-Trunk1".
VERBATIM_INTERFACE_PLATFORMS = {"linux", "paloalto", "f5", "junos", "srlinux", "aoscx", "huawei", "fortigate"}


def collector_fallback(host, primary: str) -> list[str]:
    """The host's ``fallback_collector`` (from its groups), when it is not the one already tried."""
    fallback = host.get("fallback_collector")
    return [str(fallback)] if fallback and str(fallback) != primary else []


def resolve_collector_name(host, settings: dict) -> str:
    """
    Which collector backend should talk to this host.

    In order:

      1. The host's own ``collector`` (inherited from its groups). A group may
         pin the only backend that can reach its platform -- SR Linux has no
         NAPALM driver -- so the inventory always wins. That is what lets one
         pass discover a mixed-vendor inventory.
      2. The run's collector (--collector, or settings.yaml), if it claims this
         platform.
      3. Any installed collector that claims this platform. This is what makes
         a plugin work on installation alone: pip install the thing, put a host
         on its platform in the inventory, and neither settings.yaml nor
         groups.yaml has to learn its name.
      4. The run's collector anyway, so the failure comes from the backend --
         which can say what it does support -- rather than from here.
    """
    pinned = host.get("collector")
    if pinned:
        return str(pinned)

    platform = (host.platform or "").lower()
    configured = settings.get("collector", "napalm")
    try:
        if collectors.get(configured).supports(platform):
            return configured
    except PluginNotFound:
        # An unknown name in settings is reported when the run builds its
        # collectors, with the full list of what is installed.
        return configured

    claimed = collector_for_platform(platform)
    if claimed is not None:
        logger.info(
            f"[{host.name}] '{configured}' does not support platform '{platform}'; "
            f"using '{claimed.name}', which claims it"
        )
        return claimed.name

    return configured


def _resolve_login_ip(hostname: str | None) -> str | None:
    """
    The IPv4 address the device was actually reached at, for the primary-IP
    fallback in process.py. An inventory hostname that is already an IP is
    returned unchanged; a DNS name (as the Linux server inventory uses) is
    resolved so it can be matched against the interface addresses collected from
    the device. An unresolvable name yields None, disabling that fallback.
    """
    if not hostname:
        return None
    try:
        ipaddress.ip_address(hostname)
        return hostname
    except ValueError:
        pass
    try:
        return socket.gethostbyname(hostname)
    except OSError as e:
        logger.warning(f"Could not resolve '{hostname}' to an IP: {e}")
        return None


def closes_connections(task_func):
    """Close a host's sessions when its task ends, instead of at process exit."""

    def close(host):
        for name in list(getattr(host, "connections", ())):
            try:
                host.close_connection(name)
            except Exception as e:
                logger.debug(f"[{host.name}] closing {name}: {e}")

    # A generator task (one that yields PartialResults) ends when it is
    # exhausted, not when it is called.
    if inspect.isgeneratorfunction(task_func):

        @functools.wraps(task_func)
        def wrapper(task, *args, **kwargs):
            try:
                return (yield from task_func(task, *args, **kwargs))
            finally:
                close(task.host)

    else:

        @functools.wraps(task_func)
        def wrapper(task, *args, **kwargs):
            try:
                return task_func(task, *args, **kwargs)
            finally:
                close(task.host)

    return wrapper


@closes_connections
def discover_device(
    task: Task,
    settings: dict,
    sink: Sink,
    run_collectors: dict[str, Collector],
    claimed_names: dict[str, str] | None = None,
) -> Generator[PartialResult, None, Result]:
    """
    Full discovery pipeline for a single device: collect → process → sync.

    A generator task: it yields a PartialResult before each step (every
    collection operation, then process, then sync), which is what the progress
    bar is drawn from.

    Neither half is hard-wired. `run_collectors` holds one instance of each
    backend this run needs, keyed by name (built once in main(), because a
    collector is constructed per run and called per device), and `sink` is
    whichever source of truth the run writes to. What is left here is the part
    that is neither vendor- nor target-specific.
    """
    host = task.host
    hostname = host.name.upper()
    platform = host.platform or "unknown"
    start_time = datetime.now(timezone.utc).isoformat()
    collector_name = resolve_collector_name(host, settings)
    debug = settings.get("debug", False)

    # ── 1. Collect facts (collect_facts.yml) ─────────────────────────
    # run_collectors was built from the same resolution over the same inventory,
    # so a miss here means the inventory changed underneath the run. Name it
    # rather than letting a bare KeyError read as a collection failure.
    # A group may name a second backend to try when the first cannot collect:
    # NAPALM's iosxr driver needs the router's XML agent, which Scrapli does not.
    names = [collector_name, *collector_fallback(host, collector_name)]
    total = 1
    for attempt, name in enumerate(names):
        collector = run_collectors.get(name)
        if collector is None:
            msg = (
                f"[{hostname}] No collector '{name}' was built for this run "
                f"(have: {', '.join(run_collectors) or 'none'})"
            )
            logger.error(msg)
            return Result(host=host, result={"error": msg}, failed=True)

        collect_start = time.monotonic()
        steps = collector.steps(CollectContext(task=task, platform=platform, settings=settings))
        try:
            while True:
                done, total, label = next(steps)
                # The device's steps are the collector's, then process and sync.
                yield PartialResult(host, label, progress=done / (total + 2))
        except StopIteration as collected:
            facts = collected.value
            break
        except Exception as e:
            if attempt + 1 < len(names):
                logger.warning(
                    f"[{hostname}] Collection over '{name}' failed: {e}; trying '{names[attempt + 1]}'"
                )
                # The next backend opens its own session; do not leave this one open.
                with contextlib.suppress(Exception):
                    host.close_connections()
                continue
            msg = f"[{hostname}] Collection failed: {e}"
            logger.error(msg)
            # Tell the sink this device did not answer, so a device we could not
            # gather from is visible there and not only in the run log. Looked up by
            # inventory name (which matches the NetBox name on a --from-netbox
            # re-discovery); sinks that have nowhere to record it do nothing.
            try:
                sink.mark_unreachable(host.name)
            except Exception as mark_error:
                logger.warning(f"[{hostname}] Could not flag device as unreachable: {mark_error}")
            return Result(host=host, result={"error": msg}, failed=True)
        finally:
            logger.info(f"[{hostname}] Collect over '{name}' took {time.monotonic() - collect_start:.1f}s")

    # Optionally save raw data for debugging
    if settings.get("save_raw_data", False):
        save_raw_data(
            hostname,
            facts.to_napalm(),
            output_dir=settings.get("raw_data_path", "/tmp/netbox_discovery"),
        )

    # ── 2. Process & normalize data (process_data.yml) ───────────────
    yield PartialResult(host, "process", progress=total / (total + 2))
    data: DiscoveryResult = process_facts(
        facts,
        platform=platform,
        interface_filters=settings.get("interface_filters", {}),
        device_type_mapping=settings.get("device_type_mapping", {}),
        exclude_disabled=settings.get("interface_filters", {}).get("exclude_disabled", True),
        # The address Nornir connected to. Becomes the primary IP when the
        # device has no management interface. Resolved to an IP so a DNS-named
        # host (the Linux inventory) still matches its interface addresses.
        login_ip=_resolve_login_ip(host.hostname),
        # See VERBATIM_INTERFACE_PLATFORMS.
        normalize_names=platform.lower() not in VERBATIM_INTERFACE_PLATFORMS,
        collector=collector_name,
    )

    # A NetBox-sourced host is that NetBox device: sync it under its NetBox name,
    # not the hostname it reports, or a hand-named device gets a duplicate.
    if settings.get("from_netbox") and data.device_name:
        data.device_name = host.name

    # Validate we got usable data
    if not data.is_usable():
        msg = f"[{hostname}] Processing produced no usable data (no hostname or interfaces)"
        logger.error(msg)
        return Result(host=host, result={"error": msg}, failed=True)

    # Two hosts reporting one name (sw1.a.com and sw1.b.com, or a factory default)
    # would overwrite each other and delete each other's addresses.
    # dict.setdefault is atomic, so the first worker to get here owns the name.
    if claimed_names is not None:
        owner = claimed_names.setdefault(data.device_name, host.name)
        if owner != host.name:
            msg = (
                f"[{hostname}] Reports the name '{data.device_name}', already used in "
                f"this run by host '{owner}'; not synced"
            )
            logger.error(msg)
            return Result(host=host, result={"error": msg}, failed=True)

    # ── 3. Sync to the source of truth ───────────────────────────────
    yield PartialResult(host, "sync", progress=(total + 1) / (total + 2))
    sync_start = time.monotonic()
    try:
        stats: SyncReport = sink.sync(
            SyncContext(result=data, settings=settings, start_time=start_time)
        )
    except Exception as e:
        # One line in the log and the report, not a traceback; the other devices carry on.
        msg = f"[{hostname}] Sync failed: {type(e).__name__}: {e}"
        logger.error(msg)
        logger.debug(f"[{hostname}] Sync failure detail", exc_info=True)
        return Result(host=host, result={"error": msg}, failed=True)
    finally:
        logger.info(f"[{hostname}] Sync took {time.monotonic() - sync_start:.1f}s")

    # We reached this device and gathered its facts, so it is reachable. For
    # NetBox that recovers it to "active", but only from the down states
    # discovery itself sets -- a hand-set staged/planned/decommissioning status
    # is preserved. Mirrors the mark_unreachable() above.
    try:
        sink.mark_reachable(data.device_name)
    except Exception as mark_error:
        logger.warning(f"[{hostname}] Could not flag device as reachable: {mark_error}")

    # ── 4. Report (generate_report.yml) ──────────────────────────────
    if debug:
        print_host_report(hostname, data, stats, start_time, settings)

    if settings.get("save_raw_data", False):
        save_report(
            hostname, data, stats,
            output_dir=settings.get("raw_data_path", "/tmp/netbox_discovery"),
        )

    # ── 5. Cleanup (cleanup.yml) ─────────────────────────────────────
    # Nothing sensitive to clear in Python; garbage collection handles it.

    logger.info(
        f"[{hostname}] Discovery complete: "
        f"{stats.interfaces_created} new interfaces, "
        f"{stats.ip_addresses_created} new IPs, "
        f"{stats.cables_created} cables"
    )

    # A device whose facts were collected fine but only partly landed in NetBox
    # is not a success: reporting it as one is how a NetBox overloaded into 503s
    # produces silently incomplete data behind a green run and a zero exit code.
    if not stats.succeeded:
        logger.error(
            f"[{hostname}] Sync incomplete: {len(stats.errors)} object(s) failed, "
            f"{stats.ip_addresses_failed} IP(s) not written"
        )
        return Result(host=host, result={"data": data, "stats": stats}, failed=True)

    # A duplicate IP is a data condition on the device (the same address
    # configured in two places, or already owned in that VRF), not a sync
    # failure: surface it, but let the run stay green.
    if stats.ip_addresses_duplicate:
        logger.warning(
            f"[{hostname}] {stats.ip_addresses_duplicate} duplicate IP(s) skipped "
            f"(already present in their VRF)"
            # A sink that only counts them names none.
            + (f": {', '.join(stats.duplicate_ips)}" if stats.duplicate_ips else "")
            + "; device otherwise synced"
        )

    return Result(host=host, result={"data": data, "stats": stats})


def _failure_reason(result: object) -> str:
    """
    A one-line reason for a failed host, so the run log stays readable. A
    collection/processing failure carries {"error": msg}; a partial sync carries
    {"data", "stats"} -- summarize the stat counts (and any object errors)
    rather than dumping the whole DiscoveryResult (every interface and IP) into
    the log, as the raw result dict otherwise would.
    """
    if isinstance(result, dict):
        if "error" in result:
            return str(result["error"])
        stats = result.get("stats")
        if stats is not None:
            return stats.failure_summary()
    return str(result)


def _bar(fraction: float) -> str:
    filled = round(fraction * 24)
    return f"[{'#' * filled}{'-' * (24 - filled)}] {fraction:4.0%}"


def run_with_progress(nr, task, durations: dict[str, float], on_event=None, **kwargs):
    """
    nr.run(), logging each host as it finishes; an interrupt cancels queued hosts.
    Fills `durations` with the seconds each host took, failed ones included.

    A generator task reports its steps as PartialResults. On a terminal they are
    drawn as one bar per running host -- one per busy worker thread -- above a
    bar for the whole run. `on_event`, if given, is called with each step and
    each finished host as a dict (see --json-progress).
    """
    total = len(nr.inventory.hosts)

    def timed(t):
        start = time.monotonic()
        try:
            result = task(t, **kwargs)
            if inspect.isgenerator(result):
                result = yield from result
            return result
        finally:
            durations[t.host.name] = time.monotonic() - start

    # Nornir logs every task argument, and the settings hold API tokens: bind them
    # here so that it is given none.
    with nr.stream(task=timed, name=task.__name__) as stream:
        running: dict[str, PartialResult] = {}  # host → the step it is on
        done = failed = 0
        try:
            for event in stream:
                name = event.host.name
                if isinstance(event, Result):
                    running.pop(name, None)
                    done, failed = done + 1, failed + event.failed
                    logger.info(
                        f"Progress {done}/{total}: [{name.upper()}] "
                        f"{'failed' if event.failed else 'done'}"
                    )
                    state = "failed" if event.failed else "done"
                    step, fraction = state, 1.0
                else:
                    running[name] = event
                    state, step, fraction = "running", str(event.result), event.progress or 0.0

                if on_event:
                    on_event(
                        {"host": name, "state": state, "step": step, "progress": fraction,
                         "done": done, "failed": failed, "total": total, "running": len(running)}
                    )
                width = max([len("TOTAL"), *map(len, running)])
                overall = (done + sum(p.progress or 0.0 for p in running.values())) / (total or 1)
                _console.progress(
                    [
                        f"{host.upper():<{width}} {_bar(p.progress or 0.0)}  {p.result}"
                        for host, p in running.items()
                    ]
                    + [
                        f"{'TOTAL':<{width}} {_bar(overall)}  {done}/{total} hosts, "
                        f"{len(running)} running" + (f", {failed} failed" if failed else "")
                    ]
                )
        except KeyboardInterrupt:
            # Ctrl-C, or Stop in the web UI. Hosts not yet started come back as
            # failed ("cancelled before it started"), so the caller still closes
            # its sink, reports what was written and exits non-zero.
            logger.warning("Interrupted: letting the running hosts finish, skipping the rest")
            stream.cancel()
        finally:
            _console.progress([])
        return stream.result()


# ── Main ─────────────────────────────────────────────────────────────

def _column_choice(value: str) -> tuple[str, str]:
    """--from-columns' FIELD=COLUMN, FIELD being one of DEFAULT_COLUMNS."""
    field, _, column = value.partition("=")
    if field not in DEFAULT_COLUMNS or not column.strip():
        raise argparse.ArgumentTypeError(f"'{value}': expected {'|'.join(DEFAULT_COLUMNS)}=COLUMN")
    return field, column


def build_parser() -> argparse.ArgumentParser:
    """The command line. A function so the web UI (web.py) builds its form from it."""
    parser = argparse.ArgumentParser(
        description="Network discovery to NetBox via Nornir + NAPALM/Scrapli"
    )
    parser.add_argument("--config", default="config.yaml", help="Nornir config file")
    parser.add_argument("--settings", default="settings.yaml", help="Discovery settings file")
    parser.add_argument("--site-name", help="Override site name")
    parser.add_argument(
        "--device-role",
        help="Override the NetBox device role assigned to discovered devices "
        "(created in NetBox if it doesn't exist)",
    )
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    parser.add_argument("--hosts", type=_non_empty, nargs="+", help="Limit to specific hosts")
    parser.add_argument(
        "--collector",
        default=None,
        # No fixed choices: an installed plugin's name is as valid as a built-in
        # one, and hard-coding the list here would be one more place a plugin
        # author has to be let in by hand. An unknown name is rejected when the
        # run builds its collectors, with the installed list in the message.
        help="Collection backend: napalm, scrapli, netmiko, or an installed "
        "plugin (see --list-plugins). Default: settings.yaml, or napalm. "
        "Groups that pin one in the inventory (srlinux) ignore this.",
    )
    parser.add_argument(
        "--to", "--sink",
        dest="sink",
        default=None,
        help="Where to write the discovered data: netbox, infrahub, or an "
        "installed plugin (see --list-plugins). Default: settings.yaml, or netbox.",
    )
    parser.add_argument(
        "--list-plugins",
        action="store_true",
        help="List the installed collectors and sinks, then exit. Answers "
        "'is my plugin actually installed' without starting a run.",
    )
    parser.add_argument(
        "--operations",
        nargs="+",
        choices=OPERATION_NAMES,
        metavar="OPERATION",
        help=f"What to collect: any of {', '.join(OPERATION_NAMES)}. "
        f"{' and '.join(REQUIRED)} always run. Default: settings.yaml, or everything "
        "the run needs (vrfs unless sync_vrfs is off, neighbors only with "
        "--create-cables or a sink other than netbox; vlans and firewall_policies "
        "only when listed).",
    )
    parser.add_argument(
        "--list-hosts",
        action="store_true",
        help="Print the devices this run would discover (after --from, --filter-* "
        "and --hosts), as JSON on stdout, then exit. Reads the inventory source; "
        "connects to no device and writes nothing.",
    )
    parser.add_argument(
        "--json-progress",
        action="store_true",
        help="Print every step of every host, and every finished host, as one "
        "JSON object per line on stdout -- for a program that drives the run.",
    )
    parser.add_argument("--save-raw", action="store_true", help="Save raw data to disk")
    parser.add_argument(
        "--log-file",
        nargs="?",
        const="AUTO",
        metavar="PATH",
        help="Also write logs to a file (in addition to the console). Give a path, "
        "or pass the flag alone to auto-name logs/discovery_run_<timestamp>.log. "
        "Opened in append mode, so re-runs never truncate an earlier log. Also "
        "settable with LOG_FILE (use LOG_FILE=AUTO to auto-name).",
    )
    parser.add_argument(
        "--output-file", "-o",
        nargs="?",
        const="AUTO",
        metavar="PATH",
        help="Write the run result to a JSON file for verifying results and "
        "behaviour: run metadata, aggregate totals, failed hosts, and a per-host "
        "device summary + sync stats. Give a path, or pass the flag alone to "
        "auto-name logs/discovery_report_<timestamp>.json. Also settable with "
        "OUTPUT_FILE (use OUTPUT_FILE=AUTO to auto-name).",
    )
    parser.add_argument(
        "--create-cables",
        action="store_true",
        help="Create LLDP-derived cables in NetBox (off by default; a neighbour "
        "whose device is not already in NetBox is skipped, not cabled)",
    )
    parser.add_argument(
        "--no-update-existing",
        action="store_true",
        help="Only add to NetBox. By default a device already there gets what "
        "settings' update_existing names refreshed (device type, comments, interface "
        "descriptions, VRFs, primary IP) and IPs it no longer has deleted",
    )

    # Ad-hoc device: import a single new device without editing hosts.yaml
    parser.add_argument("--device-name", type=_non_empty, help="Name of a new device to import ad-hoc")
    parser.add_argument("--device-ip", help="Management IP/hostname of the ad-hoc device")
    parser.add_argument(
        "--device-platform",
        help="Inventory platform group for the ad-hoc device (e.g. ios, eos, iosxr, nxos, linux, paloalto)",
    )

    # Where the device list comes from. Every source yields name, IP and
    # platform; the platform picks the inventory group (credentials, collector).
    parser.add_argument(
        "--from",
        dest="source",
        choices=INVENTORY_SOURCES,
        default=None,
        help="Inventory source: yaml (inventory/hosts.yaml, the default), "
        "netbox, infrahub, csv or database (SQLite; both need --from-path). "
        "Any --filter-* implies netbox.",
    )
    # Old spelling of --from netbox, kept so existing scripts and CI jobs run.
    parser.add_argument(
        "--from-netbox", dest="source", action="store_const", const="netbox",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--from-path", metavar="PATH",
        help="With --from csv / database: the CSV file or SQLite database file",
    )
    parser.add_argument(
        "--from-columns", type=_column_choice, nargs="+", metavar="FIELD=COLUMN",
        help="With --from csv / database: which column holds each field, e.g. "
        "name=Hostname ip='Mgmt IP' platform=OS (default: columns named name, ip, platform)",
    )
    parser.add_argument(
        "--filter-site", type=_non_empty, nargs="+", metavar="SLUG",
        help="With --from netbox: only devices in these site(s)",
    )
    parser.add_argument(
        "--filter-location", type=_non_empty, nargs="+", metavar="SLUG",
        help="With --from netbox: only devices in these location(s)",
    )
    parser.add_argument(
        "--filter-platform", type=_non_empty, nargs="+", metavar="SLUG",
        help="With --from netbox: only devices with these platform(s)",
    )
    parser.add_argument(
        "--filter-device", type=_non_empty, nargs="+", metavar="NAME",
        help="With --from netbox: only these device name(s) (case-insensitive)",
    )

    # NetBox branch: apply the whole run (reads and writes) inside a NetBox
    # branch instead of on main. Pairs naturally with --from-netbox to
    # re-discover into a branch you review and merge afterwards.
    parser.add_argument(
        "--netbox-branch", type=_non_empty, metavar="NAME",
        help="Scope all NetBox reads and writes to this NetBox branch "
        "(netbox-branching plugin) instead of committing directly to main. The "
        "branch must already exist in NetBox; review and merge it there once the "
        "run looks right. Works with any run mode, but is meant for --from-netbox "
        "re-discovery.",
    )
    parser.add_argument(
        "--infrahub-branch", type=_non_empty, metavar="NAME",
        help="With --to infrahub: write into this Infrahub branch (it must exist). "
        "Default: settings' infrahub_branch / INFRAHUB_BRANCH, or main.",
    )
    parser.add_argument(
        "--infrahub-mapping", type=_non_empty, metavar="PATH",
        help="With --to infrahub: the YAML mapping from discovery to your schema "
        "(see examples/infrahub/mapping.yaml). Default: settings' infrahub_mapping / INFRAHUB_MAPPING.",
    )
    parser.add_argument(
        "--check-sink",
        action="store_true",
        help="Open the destination as a run would (connect, authenticate, check "
        "the branch and, for Infrahub, the mapping against the schema), then exit. "
        "Connects to no device. NetBox creates the custom fields settings enforce.",
    )
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()

    if args.list_plugins:
        print(describe_plugins())
        return 0

    if args.device_name and not (args.device_ip and args.device_platform):
        parser.error("--device-name requires --device-ip and --device-platform")

    # Any --filter-* only makes sense against a NetBox-sourced inventory, so
    # treat it as implying --from netbox rather than silently ignoring it.
    netbox_filters = {
        "site": args.filter_site,
        "location": args.filter_location,
        "platform": args.filter_platform,
        # Case-insensitive exact match: discovery stores names upper-cased, but a
        # user re-discovering will just as likely type them lower-cased.
        "name__ie": args.filter_device,
    }
    if any(netbox_filters.values()):
        if args.source not in (None, "netbox"):
            parser.error("--filter-* options only work with --from netbox; use --hosts instead")
        args.source = "netbox"
    args.source = args.source or "yaml"

    if args.source != "yaml" and args.device_name:
        parser.error(f"--from {args.source} cannot be combined with --device-name (ad-hoc import)")
    if args.source == "netbox" and args.hosts:
        parser.error("--from netbox cannot be combined with --hosts; use --filter-device instead")
    if args.from_columns and args.source not in ("csv", "database"):
        parser.error("--from-columns only works with --from csv / database")
    if args.source in ("csv", "database") and not args.from_path:
        parser.error(f"--from {args.source} requires --from-path")

    # ── Load .env ────────────────────────────────────────────────────
    # .env (git-ignored) keeps secrets like NETBOX_TOKEN out of settings.yaml
    # and out of version control. Loaded here, before logging and settings, so
    # its values feed the LOG_FILE / OUTPUT_FILE fallbacks just below and the
    # NETBOX_URL / NETBOX_TOKEN (and other) overrides in load_settings; a real
    # environment variable still takes precedence over the file.
    try:
        env_loaded = load_secrets(ENV_FILE)
    except Exception as e:  # the selected secret engine could not be read
        sys.exit(f"Could not load secrets: {e}")

    # ── Logging ──────────────────────────────────────────────────────
    # Precedence: CLI flag → LOG_FILE / OUTPUT_FILE env var (CI parity). A value
    # of "AUTO" (or passing the flag alone) auto-names the file under logs/.
    if args.log_file is None and os.environ.get("LOG_FILE"):
        args.log_file = os.environ["LOG_FILE"]
    if args.output_file is None and os.environ.get("OUTPUT_FILE"):
        args.output_file = os.environ["OUTPUT_FILE"]
    if args.log_file == "AUTO":
        args.log_file = _auto_path("run", "log")
    if args.output_file == "AUTO":
        args.output_file = _auto_path("report", "json")

    debug = args.debug or _env_bool(os.environ.get("DEBUG", ""))
    log_level = logging.DEBUG if debug else logging.INFO
    setup_logging(log_level, args.log_file)
    if env_loaded:
        logger.debug(f"Loaded {env_loaded} variable(s) from {ENV_FILE}")
    if args.log_file:
        logger.info(f"Logging to {args.log_file}")

    # ── Load settings ────────────────────────────────────────────────
    settings = load_settings(args.settings)
    if args.site_name:
        settings["site_name"] = args.site_name
    if args.from_columns:
        settings["inventory_columns"] = {**settings.get("inventory_columns", {}), **dict(args.from_columns)}
    if args.device_role:
        settings["device_role"] = args.device_role
    if args.debug:
        settings["debug"] = True
    if args.save_raw:
        settings["save_raw_data"] = True
    if args.create_cables:
        settings["create_cables"] = True
    if args.no_update_existing:
        settings["update_existing"] = False
    if args.collector:
        settings["collector"] = args.collector
    if args.operations:
        settings["operations"] = args.operations
    if args.sink:
        settings["sink"] = args.sink
    if args.netbox_branch:
        settings["netbox_branch"] = args.netbox_branch
    if args.infrahub_branch:
        settings["infrahub_branch"] = args.infrahub_branch
    if args.infrahub_mapping:
        settings["infrahub_mapping"] = args.infrahub_mapping
    settings.setdefault("collector", "napalm")
    settings.setdefault("sink", "netbox")
    settings.setdefault("create_cables", False)
    settings.setdefault("update_existing", True)
    try:
        update_parts(settings["update_existing"])  # a misspelt part fails here, not per device
    except ValueError as e:
        logger.error(str(e))
        sys.exit(1)
    # A NetBox-sourced inventory already has each device (and its site) in
    # NetBox, so sync_to_netbox reuses that site instead of ensuring site_name.
    settings["from_netbox"] = args.source == "netbox"

    # ── Initialize Nornir ────────────────────────────────────────────
    nr = InitNornir(config_file=args.config)

    apply_env_credentials(nr)

    # ── Open the sink ────────────────────────────────────────────────
    # Opened before validation because --from netbox/infrahub can source the inventory from
    # it; it is also what the run pushes results through. A NetBox sink resolves
    # and activates any requested branch as it connects, so a bad branch name
    # fails here, before anything is collected.
    sink_name = settings.get("sink", "netbox")
    # How many devices are synced at once. Any sink needs this to size its own
    # connection pool, so it goes in settings rather than being handed to one
    # sink as a special case.
    settings["num_workers"] = nr.config.runner.options.get("num_workers", 10)
    sink = None
    # --list-hosts only reads, and opening a sink may write (NetBox custom fields).
    if not args.list_hosts:
        try:
            sink = sinks.create(sink_name, settings)
            sink.open()
        except PluginNotFound as e:
            logger.error(str(e))
            sys.exit(1)
        except Exception as e:
            logger.error(f"Could not open the '{sink_name}' sink: {e}")
            sys.exit(1)
        if args.check_sink:
            sink.close()
            print(json.dumps({"sink": sink_name, "ok": True}))
            return 0

    # ── Inventory source / scope ─────────────────────────────────────
    skipped: dict[str, str] = {}  # devices the source has that cannot be collected: name → why
    # File rows without a valid IP: a run refuses them, a preview lists them (row → why).
    invalid: dict[str, str] | None = {} if args.list_hosts else None
    try:
        if args.source == "netbox":
            inventory_client = sink.client if sink and sink_name == "netbox" else NetboxClient(
                url=settings["netbox_url"], token=settings["netbox_token"],
                validate_certs=settings.get("netbox_validate_certs", True),
                branch=settings.get("netbox_branch"),
            )
            skipped = load_inventory_from_netbox(nr, inventory_client, netbox_filters, settings)
        elif args.source == "infrahub":
            inventory_client = sink.client if sink and sink_name == "infrahub" else make_infrahub_client(settings)
            skipped = load_inventory_from_infrahub(nr, inventory_client, settings)
        elif args.source == "csv":
            skipped = load_inventory_from_csv(nr, args.from_path, settings, invalid)
        elif args.source == "database":
            skipped = load_inventory_from_database(nr, args.from_path, settings, invalid)
    except Exception as e:
        logger.error(f"Could not load the inventory from {args.source}: {e}")
        sys.exit(1)
    if args.source != "yaml" and not nr.inventory.hosts and not invalid:
        logger.error(f"No usable devices found in {args.source}; nothing to do")
        sys.exit(1)

    if args.device_name:
        # Ad-hoc device: inject it and limit the run to just that device
        add_ad_hoc_device(nr, args.device_name, args.device_ip, args.device_platform)
        nr = nr.filter(filter_func=lambda h: h.name == args.device_name)
    elif args.hosts:
        unknown = sorted(set(args.hosts) - set(nr.inventory.hosts))
        if unknown:
            logger.error(f"Not in the inventory: {', '.join(unknown)}")
            sys.exit(1)
        nr = nr.filter(filter_func=lambda h: h.name in args.hosts)

    if args.list_hosts:
        print(
            json.dumps(
                {
                    "hosts": [
                        {
                            "name": host.name,
                            "address": host.hostname,
                            "platform": host.platform,
                            "groups": [group.name for group in host.groups],
                            # The site the sync files it under: its own in NetBox, else site_name.
                            "site": host.data.get("site") or settings.get("site_name"),
                            "collector": resolve_collector_name(host, settings),
                        }
                        for host in nr.inventory.hosts.values()
                    ],
                    # What the source has but this run would leave out: name → why.
                    "skipped": skipped,
                    # Rows to fix before a run will start: "row 5 (r2)" → why.
                    "invalid": invalid or {},
                }
            )
        )
        return 0

    # ── Build this run's collectors ──────────────────────────────────
    # One instance per backend the inventory actually needs, built here rather
    # than per device: a collector is documented as constructed once per run, so
    # anything expensive and device-independent can live in its __init__. Doing
    # it up front also means an unknown collector name fails before the first
    # SSH session rather than once per host.
    try:
        run_collectors = {
            name: collectors.create(name, settings)
            for name in sorted(
                {
                    name
                    for h in nr.inventory.hosts.values()
                    for primary in [resolve_collector_name(h, settings)]
                    for name in [primary, *collector_fallback(h, primary)]
                }
            )
        }
    except PluginNotFound as e:
        logger.error(str(e))
        sys.exit(1)
    logger.debug(f"Collectors for this run: {', '.join(run_collectors) or 'none'}")

    # ── 1. Validate (validate.yml) ───────────────────────────────────
    if not run_validation(settings, nr):
        sys.exit(1)
    # ── 2-5. Run discovery on all hosts ──────────────────────────────
    logger.info(f"Starting discovery for {len(nr.inventory.hosts)} hosts")
    start = datetime.now(timezone.utc)

    durations: dict[str, float] = {}
    results = run_with_progress(
        nr,
        task=discover_device,
        durations=durations,
        on_event=(lambda e: print(json.dumps(e), flush=True)) if args.json_progress else None,
        settings=settings,
        sink=sink,
        run_collectors=run_collectors,
        claimed_names={},
    )

    # Before the report: a sink may still have writes shared by several devices.
    close_failed = False
    try:
        sink.close()
    except Exception as e:
        logger.error(f"Closing the '{sink_name}' sink failed: {e}")
        close_failed = True

    # Branching is specific to the NetBox sink (the netbox-branching plugin);
    # any other sink simply has no branch to report.
    branch_name = getattr(getattr(sink, "client", None), "branch_name", None)

    # ── Aggregate results ────────────────────────────────────────────
    elapsed = (datetime.now(timezone.utc) - start).total_seconds()
    host_results: dict[str, tuple[DiscoveryResult, SyncReport]] = {}
    # name → {"reason", and (for a partial sync) "data"/"stats"} so a failed host
    # still appears in the summary and JSON report with what it managed to land,
    # not just as a bare name.
    failed_hosts: dict[str, dict] = {}

    for host_name, multi_result in results.items():
        # multi_result.failed is any(subtask.failed), which trips on failures
        # discover_device already handled: a NAPALM attempt that succeeded on
        # retry, or the optional CDP command on platforms without CDP. Only the
        # main task's result decides whether the host was actually discovered.
        main_result = multi_result[0]
        result = main_result.result
        if main_result.failed:
            reason = _failure_reason(result)
            logger.error(f"[{host_name.upper()}] FAILED: {reason}")
            detail: dict = {"reason": reason}
            # A partial sync carries the data/stats gathered before it failed;
            # a collection/processing failure only carries an error string.
            if isinstance(result, dict) and "data" in result:
                detail["data"] = result["data"]
                detail["stats"] = result["stats"]
            failed_hosts[host_name] = detail
            continue
        if isinstance(result, dict) and "data" in result:
            host_results[host_name] = (result["data"], result["stats"])

    # ── Final summary ────────────────────────────────────────────────
    print_summary_report(host_results, failed_hosts, elapsed, skipped)
    log_run_timing(elapsed, durations)

    # Persist the whole run to a JSON file when asked, so results can be diffed
    # and verified after the fact (the point of a first production run).
    if args.output_file:
        run_meta = {
            "started_at": start.isoformat(),
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "elapsed_seconds": round(elapsed, 1),
            "command": " ".join(sys.argv),
            "source": args.source,
            "filters": {k: v for k, v in netbox_filters.items() if v},
            "netbox_url": settings.get("netbox_url"),
            "netbox_branch": branch_name,
            "site_name": settings.get("site_name"),
            "collector": settings.get("collector"),
            "sink": sink.name,
        }
        save_summary_report(
            host_results, failed_hosts, elapsed, args.output_file, run_meta, skipped
        )

    if branch_name:
        logger.info(
            f"Changes were written to NetBox branch '{branch_name}' "
            f"(schema_id={sink.client.branch_schema_id}), not to main. Review the diff "
            f"and merge the branch in NetBox to apply them."
        )

    if failed_hosts or close_failed:
        sys.exit(1)


if __name__ == "__main__":
    main()

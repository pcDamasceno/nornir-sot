#!/usr/bin/env python3
"""
Network Discovery to NetBox - Nornir-based replacement for pb_to_netbox.yaml

Orchestrator script that mirrors the Ansible role's tasks/main.yml:
  1. validate    → tasks/validate.py      (validate.yml)
  2. collect     → tasks/collect.py       (collect_facts.yml)
  3. process     → tasks/process.py       (process_data.yml)
  4. netbox sync → tasks/netbox_sync.py   (create_site/device/interfaces/ip/cables.yml)
  5. report      → tasks/report.py        (generate_report.yml + cleanup.yml)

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

Environment overrides (take precedence over settings.yaml, useful for CI):
    NETBOX_URL, NETBOX_TOKEN, NETBOX_VALIDATE_CERTS,
    SITE_NAME, TENANT, DEVICE_ROLE, RAW_DATA_PATH,
    LLDP_ENABLED, SAVE_RAW_DATA, DEBUG,
    DEVICE_USERNAME, DEVICE_PASSWORD  (login credentials for the devices)
"""

import argparse
import logging
import os
import sys
from datetime import datetime, timezone

import yaml
from nornir import InitNornir
from nornir.core.inventory import Host, ParentGroups
from nornir.core.task import Result, Task

from netbox_client import NetboxClient
from tasks.collect import collect_napalm, collect_scrapli, save_raw_data
from tasks.collect_netmiko import collect_netmiko
from tasks.netbox_sync import SyncStats, sync_to_netbox
from tasks.process import ProcessedData, process_napalm_data
from tasks.report import print_host_report, print_summary_report, save_report
from tasks.validate import run_validation

logger = logging.getLogger("discovery")


# ── Settings ─────────────────────────────────────────────────────────

# Environment variable → settings key (string values)
ENV_SETTINGS = {
    "NETBOX_URL": "netbox_url",
    "NETBOX_TOKEN": "netbox_token",
    "SITE_NAME": "site_name",
    "TENANT": "tenant",
    "DEVICE_ROLE": "device_role",
    "RAW_DATA_PATH": "raw_data_path",
}

# Environment variable → settings key (boolean values)
ENV_BOOL_SETTINGS = {
    "NETBOX_VALIDATE_CERTS": "netbox_validate_certs",
    "LLDP_ENABLED": "lldp_enabled",
    "SAVE_RAW_DATA": "save_raw_data",
    "DEBUG": "debug",
}


def _env_bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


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

    return settings


# ── Ad-hoc device injection ──────────────────────────────────────────

def add_ad_hoc_device(nr, name: str, ip: str, platform_group: str) -> None:
    """
    Add a device to the Nornir inventory at runtime, without touching
    inventory/hosts.yaml. The device inherits connection options and
    credentials from the given platform group (ios/eos/iosxr/nxos) and
    the inventory defaults.
    """
    inv = nr.inventory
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


# ── Per-host discovery task (runs inside Nornir) ─────────────────────

def discover_device(task: Task, settings: dict, nb: NetboxClient) -> Result:
    """
    Full discovery pipeline for a single device.
    Mirrors the role's tasks/main.yml include chain.
    """
    host = task.host
    hostname = host.name.upper()
    platform = host.platform or "unknown"
    start_time = datetime.now(timezone.utc).isoformat()
    # A group may pin the only backend that can talk to its platform (SR Linux
    # has no NAPALM driver), so inventory wins over the run-wide default. That
    # is what lets a mixed inventory be discovered in a single pass.
    collector = host.get("collector") or settings.get("collector", "napalm")
    debug = settings.get("debug", False)

    # ── 1. Collect facts (collect_facts.yml) ─────────────────────────
    try:
        if collector == "scrapli":
            napalm_data = collect_scrapli(task, platform)
        elif collector == "netmiko":
            napalm_data = collect_netmiko(task, platform)
        else:
            napalm_data = collect_napalm(
                task,
                getters=settings.get("napalm_getters", ["facts", "interfaces"]),
                max_retries=settings.get("max_retries", 2),
                retry_delay=settings.get("retry_delay", 5),
            )
    except Exception as e:
        msg = f"[{hostname}] Collection failed: {e}"
        logger.error(msg)
        return Result(host=host, result={"error": msg}, failed=True)

    # Optionally save raw data for debugging
    if settings.get("save_raw_data", False):
        save_raw_data(
            hostname,
            napalm_data,
            output_dir=settings.get("raw_data_path", "/tmp/netbox_discovery"),
        )

    # ── 2. Process & normalize data (process_data.yml) ───────────────
    data: ProcessedData = process_napalm_data(
        napalm_data=napalm_data,
        platform=platform,
        interface_filters=settings.get("interface_filters", {}),
        device_type_mapping=settings.get("device_type_mapping", {}),
        exclude_disabled=settings.get("interface_filters", {}).get("exclude_disabled", True),
        # The address Nornir connected to. Becomes the primary IP when the
        # device has no management interface.
        login_ip=host.hostname,
    )

    # Validate we got usable data
    if not data.device.hostname or not data.interfaces:
        msg = f"[{hostname}] Processing produced no usable data (no hostname or interfaces)"
        logger.error(msg)
        return Result(host=host, result={"error": msg}, failed=True)

    # ── 3. Sync to NetBox (create_site/device/interfaces/ip/cables) ──
    # Inject the host platform so netbox_sync can create the Platform object
    settings["_host_platform"] = platform

    stats: SyncStats = sync_to_netbox(
        nb=nb,
        data=data,
        settings=settings,
        start_time=start_time,
    )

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
        f"{stats.interfaces_created} interfaces, "
        f"{stats.ip_addresses_created} IPs, "
        f"{stats.cables_created} cables"
    )

    return Result(host=host, result={"data": data, "stats": stats})


# ── Main ─────────────────────────────────────────────────────────────

def main():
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
    parser.add_argument("--hosts", nargs="*", help="Limit to specific hosts")
    parser.add_argument(
        "--collector",
        choices=["napalm", "scrapli", "netmiko"],
        default=None,
        help="Collection backend (default: settings.yaml value, or napalm). "
        "Groups that pin one in the inventory (srlinux) ignore this.",
    )
    parser.add_argument("--save-raw", action="store_true", help="Save raw data to disk")

    # Ad-hoc device: import a single new device without editing hosts.yaml
    parser.add_argument("--device-name", help="Name of a new device to import ad-hoc")
    parser.add_argument("--device-ip", help="Management IP/hostname of the ad-hoc device")
    parser.add_argument(
        "--device-platform",
        help="Inventory platform group for the ad-hoc device (e.g. ios, eos, iosxr, nxos)",
    )
    args = parser.parse_args()

    if args.device_name and not (args.device_ip and args.device_platform):
        parser.error("--device-name requires --device-ip and --device-platform")

    # ── Logging ──────────────────────────────────────────────────────
    log_level = logging.DEBUG if args.debug else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # ── Load settings ────────────────────────────────────────────────
    settings = load_settings(args.settings)
    if args.site_name:
        settings["site_name"] = args.site_name
    if args.device_role:
        settings["device_role"] = args.device_role
    if args.debug:
        settings["debug"] = True
    if args.save_raw:
        settings["save_raw_data"] = True
    if args.collector:
        settings["collector"] = args.collector
    settings.setdefault("collector", "napalm")

    # ── Initialize Nornir ────────────────────────────────────────────
    nr = InitNornir(config_file=args.config)

    # Device credentials from environment (override inventory defaults)
    if os.environ.get("DEVICE_USERNAME"):
        nr.inventory.defaults.username = os.environ["DEVICE_USERNAME"]
    if os.environ.get("DEVICE_PASSWORD"):
        nr.inventory.defaults.password = os.environ["DEVICE_PASSWORD"]

    # Ad-hoc device: inject it and limit the run to just that device
    if args.device_name:
        add_ad_hoc_device(nr, args.device_name, args.device_ip, args.device_platform)
        nr = nr.filter(filter_func=lambda h: h.name == args.device_name)
    elif args.hosts:
        nr = nr.filter(filter_func=lambda h: h.name in args.hosts)

    # ── 1. Validate (validate.yml) ───────────────────────────────────
    if not run_validation(settings, nr):
        sys.exit(1)

    # ── Initialize NetBox client ─────────────────────────────────────
    nb = NetboxClient(
        url=settings["netbox_url"],
        token=settings["netbox_token"],
        validate_certs=settings.get("netbox_validate_certs", False),
    )

    # ── 2-5. Run discovery on all hosts ──────────────────────────────
    logger.info(f"Starting discovery for {len(nr.inventory.hosts)} hosts")
    start = datetime.now(timezone.utc)

    results = nr.run(task=discover_device, settings=settings, nb=nb)

    # ── Aggregate results ────────────────────────────────────────────
    elapsed = (datetime.now(timezone.utc) - start).total_seconds()
    host_results: dict[str, tuple[ProcessedData, SyncStats]] = {}
    failed_hosts: list[str] = []

    for host_name, multi_result in results.items():
        # multi_result.failed is any(subtask.failed), which trips on failures
        # discover_device already handled: a NAPALM attempt that succeeded on
        # retry, or the optional CDP command on platforms without CDP. Only the
        # main task's result decides whether the host was actually discovered.
        main_result = multi_result[0]
        if main_result.failed:
            failed_hosts.append(host_name)
            logger.error(f"[{host_name.upper()}] FAILED: {main_result.result}")
            continue
        host_data = main_result.result
        if isinstance(host_data, dict) and "data" in host_data:
            host_results[host_name] = (host_data["data"], host_data["stats"])

    # ── Final summary ────────────────────────────────────────────────
    print_summary_report(host_results, failed_hosts, elapsed)

    if failed_hosts:
        sys.exit(1)


if __name__ == "__main__":
    main()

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
"""

import argparse
import logging
import sys
from datetime import datetime, timezone

import yaml
from nornir import InitNornir
from nornir.core.task import Result, Task

from netbox_client import NetboxClient
from tasks.collect import collect_napalm, collect_scrapli, save_raw_data
from tasks.netbox_sync import SyncStats, sync_to_netbox
from tasks.process import ProcessedData, process_napalm_data
from tasks.report import print_host_report, print_summary_report, save_report
from tasks.validate import run_validation

logger = logging.getLogger("discovery")


# ── Settings ─────────────────────────────────────────────────────────

def load_settings(path: str = "settings.yaml") -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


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
    collector = settings.get("collector", "napalm")
    debug = settings.get("debug", False)

    # ── 1. Collect facts (collect_facts.yml) ─────────────────────────
    try:
        if collector == "scrapli":
            napalm_data = collect_scrapli(task, platform)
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
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    parser.add_argument("--hosts", nargs="*", help="Limit to specific hosts")
    parser.add_argument(
        "--collector",
        choices=["napalm", "scrapli"],
        default="napalm",
        help="Collection backend (default: napalm)",
    )
    parser.add_argument("--save-raw", action="store_true", help="Save raw data to disk")
    args = parser.parse_args()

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
    if args.debug:
        settings["debug"] = True
    if args.save_raw:
        settings["save_raw_data"] = True
    settings["collector"] = args.collector

    # ── Initialize Nornir ────────────────────────────────────────────
    nr = InitNornir(config_file=args.config)
    if args.hosts:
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
        if multi_result.failed:
            failed_hosts.append(host_name)
            logger.error(f"[{host_name.upper()}] FAILED: {multi_result[0].result}")
            continue
        host_data = multi_result[0].result
        if isinstance(host_data, dict) and "data" in host_data:
            host_results[host_name] = (host_data["data"], host_data["stats"])

    # ── Final summary ────────────────────────────────────────────────
    print_summary_report(host_results, failed_hosts, elapsed)

    if failed_hosts:
        sys.exit(1)


if __name__ == "__main__":
    main()

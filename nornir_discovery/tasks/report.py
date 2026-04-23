"""
report.py - Generate discovery reports.
Equivalent to: roles/autonetops_discovery_to_netbox/tasks/generate_report.yml
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from tasks.netbox_sync import SyncStats
from tasks.process import ProcessedData

logger = logging.getLogger("discovery.report")


def print_host_report(
    hostname: str,
    data: ProcessedData,
    stats: SyncStats,
    start_time: str,
    settings: dict,
) -> None:
    """Print per-host discovery report matching generate_report.yml output."""
    end_time = datetime.now(timezone.utc).isoformat()
    netbox_url = settings.get("netbox_url", "")

    physical = sum(1 for i in data.interfaces if not i.is_virtual)
    virtual = sum(1 for i in data.interfaces if i.is_virtual)
    enabled = sum(1 for i in data.interfaces if i.enabled)
    ips_with_intf = len(set(ip.interface for ip in data.ip_addresses))

    report = f"""
{'=' * 50}
NETBOX DISCOVERY REPORT - {hostname}
{'=' * 50}
  Device Information:
  ├─ Hostname     : {data.device.hostname}
  ├─ Model        : {data.device.model}
  ├─ Serial       : {data.device.serial_number}
  ├─ OS Version   : {data.device.os_version}
  ├─ Vendor       : {data.device.vendor}
  ├─ FQDN         : {data.device.fqdn}
  └─ Device Type  : {data.device.device_type}

  Discovery Results:
  ├─ Site          : {'Created' if stats.site_created else 'Exists'}
  ├─ Device        : {'Created' if stats.device_created else 'Updated'}
  ├─ Interfaces    : {stats.interfaces_created} created
  ├─ IP Addresses  : {stats.ip_addresses_created} created, {stats.ip_addresses_failed} failed
  ├─ Cables        : {stats.cables_created} created, {stats.cables_skipped} skipped
  └─ Primary IPv4  : {data.primary_ipv4 or 'Not set'}

  Interface Breakdown:
  ├─ Total         : {len(data.interfaces)}
  ├─ Physical      : {physical}
  ├─ Virtual       : {virtual}
  ├─ Enabled       : {enabled}
  └─ With IPs      : {ips_with_intf}

  LLDP Neighbors:
  ├─ Discovered    : {len(data.lldp_neighbors)}"""

    for n in data.lldp_neighbors:
        report += f"\n  │  {n.local_interface} → {n.remote_hostname}:{n.remote_interface}"

    if stats.errors:
        report += f"\n\n  Errors ({len(stats.errors)}):"
        for err in stats.errors:
            report += f"\n  ├─ {err}"

    report += f"\n{'=' * 50}"
    logger.info(report)


def print_summary_report(
    host_results: dict[str, tuple[ProcessedData, SyncStats]],
    failed_hosts: list[str],
    elapsed: float,
) -> None:
    """Print the final aggregate summary (like the playbook recap)."""
    total_intf = 0
    total_ips = 0
    total_cables = 0

    for hostname, (data, stats) in host_results.items():
        total_intf += stats.interfaces_created
        total_ips += stats.ip_addresses_created
        total_cables += stats.cables_created

    print(f"\n{'=' * 60}")
    print("DISCOVERY SUMMARY")
    print("=" * 60)
    print(f"  Hosts processed : {len(host_results) + len(failed_hosts)}")
    print(f"  Successful      : {len(host_results)}")
    print(f"  Failed          : {len(failed_hosts)} {failed_hosts if failed_hosts else ''}")
    print(f"  Interfaces      : {total_intf}")
    print(f"  IP Addresses    : {total_ips}")
    print(f"  Cables (LLDP)   : {total_cables}")
    print(f"  Elapsed time    : {elapsed:.1f}s")
    print("=" * 60)

    if host_results:
        print("\n  Per-host breakdown:")
        for hostname, (data, stats) in host_results.items():
            print(
                f"    {hostname:20s} | "
                f"intf={stats.interfaces_created:3d} "
                f"ips={stats.ip_addresses_created:3d} "
                f"cables={stats.cables_created:2d} "
                f"errors={len(stats.errors)}"
            )
        print()


def save_report(
    hostname: str,
    data: ProcessedData,
    stats: SyncStats,
    output_dir: str = "/tmp/netbox_discovery",
) -> None:
    """Save structured report JSON to disk (mirrors save_raw_data + generate_report)."""
    path = Path(output_dir)
    path.mkdir(parents=True, exist_ok=True)

    report = {
        "hostname": hostname,
        "device": asdict(data.device),
        "interfaces_count": len(data.interfaces),
        "ip_addresses_count": len(data.ip_addresses),
        "lldp_neighbors_count": len(data.lldp_neighbors),
        "primary_ipv4": data.primary_ipv4,
        "stats": asdict(stats),
    }

    filepath = path / f"{hostname}_report.json"
    filepath.write_text(json.dumps(report, indent=2, default=str))
    logger.info(f"[{hostname}] Report saved to {filepath}")

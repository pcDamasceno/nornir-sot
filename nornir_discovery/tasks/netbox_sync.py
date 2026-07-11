"""
netbox_sync.py - Push discovered data to NetBox.
Equivalent to:
  - roles/autonetops_discovery_to_netbox/tasks/create_site.yml
  - roles/autonetops_discovery_to_netbox/tasks/create_device.yml
  - roles/autonetops_discovery_to_netbox/tasks/create_interfaces.yml
  - roles/autonetops_discovery_to_netbox/tasks/create_ip_addresses.yml
  - roles/autonetops_discovery_to_netbox/tasks/create_cables.yml
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from helpers import extract_interface_type, is_management_interface
from netbox_client import NetboxClient
from tasks.process import ProcessedData

logger = logging.getLogger("discovery.netbox_sync")


@dataclass
class SyncStats:
    site_created: bool = False
    device_created: bool = False
    interfaces_created: int = 0
    interfaces_existing: int = 0
    ip_addresses_created: int = 0
    ip_addresses_failed: int = 0
    cables_created: int = 0
    cables_skipped: int = 0
    cables_failed: int = 0
    errors: list[str] = field(default_factory=list)


def sync_to_netbox(
    nb: NetboxClient,
    data: ProcessedData,
    settings: dict,
    start_time: str,
) -> SyncStats:
    """
    Push all discovered data to NetBox.
    Orchestrates: site → device → interfaces → IPs → cables.
    """
    stats = SyncStats()
    hostname = data.netbox_device_name
    site_name = settings.get("site_name", "prod")
    debug = settings.get("debug", False)

    # ── 1. Create site (create_site.yml) ─────────────────────────────
    logger.info(f"[{hostname}] Ensuring site '{site_name}'...")
    site = nb.ensure_site(site_name, tenant=settings.get("tenant", "DB_NET"))
    stats.site_created = True

    # ── 2. Create device (create_device.yml) ─────────────────────────
    logger.info(f"[{hostname}] Ensuring manufacturer, device type, device...")

    # Manufacturer
    vendor = data.device.vendor or "Unknown"
    manufacturer = nb.ensure_manufacturer(vendor.title())

    # Device type
    device_type = nb.ensure_device_type(data.device.device_type, manufacturer.id)
    if debug:
        logger.debug(
            f"Device Type: {data.device.device_type} | "
            f"Manufacturer: {vendor.title()}"
        )

    # Device role & platform
    device_role = nb.ensure_device_role(settings.get("device_role", "Unknown"))
    platform_name = settings.get("_host_platform", "UNKNOWN").upper()
    nb_platform = nb.ensure_platform(platform_name)

    # Device itself
    comments = (
        f"Auto-discovered on {start_time}\n"
        f"Hostname: {data.device.hostname}\n"
        f"Model: {data.device.model}\n"
        f"OS Version: {data.device.os_version}\n"
        f"Uptime: {data.device.uptime}\n"
        f"FQDN: {data.device.fqdn}\n"
        f"Serial: {data.device.serial_number}"
    )
    device = nb.ensure_device(
        name=hostname,
        site_id=site.id,
        device_type_id=device_type.id,
        device_role_id=device_role.id,
        platform_id=nb_platform.id,
        serial=data.device.serial_number,
        comments=comments,
    )
    stats.device_created = True
    logger.info(
        f"[{hostname}] Device synced (id={device.id}), "
        f"type={data.device.device_type}, serial={data.device.serial_number}"
    )

    # ── 3. Create interfaces (create_interfaces.yml) ─────────────────
    logger.info(f"[{hostname}] Creating {len(data.interfaces)} interfaces...")
    created_interfaces: dict[str, object] = {}  # name → nb interface obj

    for intf in data.interfaces:
        if not intf.enabled:
            continue

        intf_dict = {
            "name": intf.name,
            "type": intf.type,
            "enabled": intf.enabled,
            "mac_address": intf.mac_address,
            "mtu": intf.mtu,
            "description": intf.description,
            "speed": intf.speed,
        }
        nb_intf = nb.ensure_interface(device.id, intf_dict)
        if nb_intf:
            created_interfaces[intf.name] = nb_intf
            stats.interfaces_created += 1
        else:
            stats.errors.append(f"Failed to create interface {intf.name}")

    logger.info(f"[{hostname}] {stats.interfaces_created} interfaces synced")

    # ── 4. Create VRF + IP addresses (create_ip_addresses.yml) ───────
    logger.info(f"[{hostname}] Creating VRF and {len(data.ip_addresses)} IP addresses...")
    vrf = nb.ensure_vrf(f"default_{site_name}")

    # ACI and SD-WAN devices report addresses on interfaces the collector
    # doesn't return, so their IPs must not be dropped just because the
    # interface wasn't synced above.
    platform = (data.platform or settings.get("_host_platform", "")).lower()
    keep_unmatched_ips = any(key in platform for key in ("aci", "sdwan", "sd-wan"))

    primary_ip4_id = None

    for ip in data.ip_addresses:
        nb_intf = created_interfaces.get(ip.interface)
        if nb_intf is None:
            if not keep_unmatched_ips:
                if debug:
                    logger.debug(
                        f"[{hostname}] Skipping IP {ip.address} - "
                        f"interface '{ip.interface}' not in NetBox"
                    )
                continue
            nb_intf = nb.ensure_interface(device.id, {
                "name": ip.interface,
                "type": extract_interface_type(ip.interface),
                "enabled": True,
                "description": f"Auto-created for discovered IP {ip.address}",
            })
            if nb_intf is None:
                stats.ip_addresses_failed += 1
                stats.errors.append(
                    f"Failed to create interface {ip.interface} for IP {ip.address}"
                )
                continue
            created_interfaces[ip.interface] = nb_intf
            stats.interfaces_created += 1

        ip_obj = nb.ensure_ip_address(
            address=ip.address,
            interface_id=nb_intf.id,
            vrf_id=vrf.id,
            role=ip.role,
            description=f"{hostname} - {ip.interface}",
        )
        if ip_obj:
            stats.ip_addresses_created += 1
            # Track the chosen primary (management IP, or the login IP when no
            # management interface was found) for primary assignment
            if primary_ip4_id is None and ip.ip_version == "ipv4" and ip.address == data.primary_ipv4:
                primary_ip4_id = ip_obj.id
        else:
            stats.ip_addresses_failed += 1

    # Set primary IP (mirrors the netbox_device update in create_ip_addresses.yml)
    if primary_ip4_id:
        nb.set_primary_ip(device.id, primary_ip4_id, family="ipv4")
        logger.info(f"[{hostname}] Primary IPv4 set to {data.primary_ipv4}")
    elif data.primary_ipv4:
        logger.warning(f"[{hostname}] Primary IP candidate {data.primary_ipv4} found but could not set as primary")

    logger.info(
        f"[{hostname}] {stats.ip_addresses_created} IPs created, "
        f"{stats.ip_addresses_failed} failed"
    )

    # ── 5. Create cables via LLDP (create_cables.yml) ────────────────
    if not settings.get("lldp_enabled", True) or not data.lldp_neighbors:
        logger.info(f"[{hostname}] LLDP cable creation skipped")
        return stats

    logger.info(f"[{hostname}] Processing {len(data.lldp_neighbors)} LLDP neighbors for cables...")
    cable_defaults = settings.get("cable_defaults", {})
    exclude_management = settings.get("lldp_exclude_management", True)

    for neighbor in data.lldp_neighbors:
        local_intf_name = neighbor.local_interface
        remote_hostname = neighbor.remote_hostname
        remote_port = neighbor.remote_interface

        # Neighbours heard on a management port sit on the shared OOB network,
        # so they are reachable, not cabled. Turning them into point-to-point
        # cables invents links that don't exist.
        if exclude_management and is_management_interface(local_intf_name):
            if debug:
                logger.debug(
                    f"[{hostname}] Skipping cable on management interface "
                    f"'{local_intf_name}' → {remote_hostname}:{remote_port}"
                )
            stats.cables_skipped += 1
            continue

        # Get local interface
        local_nb_intf = created_interfaces.get(local_intf_name)
        if not local_nb_intf:
            local_nb_intf = nb.get_interface(device.id, local_intf_name)
        if not local_nb_intf:
            if debug:
                logger.debug(
                    f"[{hostname}] Skipping cable - "
                    f"local intf '{local_intf_name}' not found"
                )
            stats.cables_skipped += 1
            continue

        # Check if remote device exists
        remote_device = nb.get_device(remote_hostname)
        if not remote_device:
            if settings.get("lldp_create_missing_devices", False):
                # Create placeholder device (mirrors the Ansible block)
                logger.info(f"[{hostname}] Creating placeholder device '{remote_hostname}'")
                remote_device = nb.ensure_device(
                    name=remote_hostname,
                    site_id=site.id,
                    device_type_id=device_type.id,
                    device_role_id=device_role.id,
                    platform_id=nb_platform.id,
                    comments=(
                        f"Placeholder device created via LLDP discovery from {hostname}\n"
                        f"Discovered on {start_time}\n"
                        f"System Description: {neighbor.remote_system_description or 'Unknown'}"
                    ),
                )
            else:
                if debug:
                    logger.debug(
                        f"[{hostname}] Skipping cable - "
                        f"remote device '{remote_hostname}' not in NetBox"
                    )
                stats.cables_skipped += 1
                continue

        # Ensure remote interface exists
        remote_nb_intf = nb.get_interface(remote_device.id, remote_port)
        if not remote_nb_intf:
            remote_nb_intf = nb.ensure_interface(remote_device.id, {
                "name": remote_port,
                "type": extract_interface_type(remote_port),
                "enabled": True,
                "description": f"Auto-created for LLDP connection from {hostname}:{local_intf_name}",
            })
        if not remote_nb_intf:
            stats.cables_failed += 1
            stats.errors.append(
                f"Failed to create remote interface {remote_hostname}:{remote_port}"
            )
            continue

        # Create cable
        cable = nb.create_cable(
            a_intf_id=local_nb_intf.id,
            b_intf_id=remote_nb_intf.id,
            cable_type=cable_defaults.get("type", "cat6"),
            status=cable_defaults.get("status", "connected"),
            label=f"LLDP: {hostname}:{local_intf_name} <-> {remote_hostname}:{remote_port}",
        )
        if cable:
            stats.cables_created += 1
        else:
            stats.cables_skipped += 1  # likely already exists

    logger.info(
        f"[{hostname}] Cables: {stats.cables_created} created, "
        f"{stats.cables_skipped} skipped, {stats.cables_failed} failed"
    )

    return stats

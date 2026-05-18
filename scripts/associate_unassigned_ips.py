#!/usr/bin/env python3
"""
NetBox IP Address Association Script

This script finds unassigned IP addresses in NetBox with descriptions
in the format "hostname - port" and associates them with the corresponding
device interface.

Requirements:
    - pynetbox
    - click
    - python-dotenv (optional, for loading environment variables)

Usage:
    python3 associate_unassigned_ips.py --url https://netbox.example.com --token YOUR_TOKEN

    Or set environment variables:
    export NETBOX_URL="https://netbox.example.com"
    export NETBOX_TOKEN="YOUR_TOKEN"
    python3 associate_unassigned_ips.py
"""

import os
import sys
import re
from typing import Optional, Tuple, List, Dict
import logging

import urllib3
import requests
import click
import pynetbox

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


class _HttpsRewriteSession(requests.Session):
    """Rewrites http:// pagination links to https:// before sending."""

    def request(self, method, url, **kwargs):
        if url.startswith("http://"):
            url = "https://" + url[len("http://"):]
        return super().request(method, url, **kwargs)

# Optional: load environment variables from .env file
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


class NetBoxIPAssociator:
    """Handles association of unassigned IP addresses to interfaces in NetBox."""

    def __init__(self, netbox_url: str, netbox_token: str, verify_ssl: bool = True):
        """
        Initialize NetBox connection.

        Args:
            netbox_url: NetBox instance URL
            netbox_token: NetBox API token
            verify_ssl: Whether to verify SSL certificates
        """
        self.nb = pynetbox.api(netbox_url, token=netbox_token)
        session = _HttpsRewriteSession()
        session.verify = False
        self.nb.http_session = session

        logger.info(f"Connected to NetBox at {netbox_url}")

    def parse_description(self, description: str) -> Optional[Tuple[str, str]]:
        """
        Parse IP address description to extract hostname and interface.

        Expected formats:
            - "hostname - interface"
            - "hostname-interface"

        Args:
            description: IP address description string

        Returns:
            Tuple of (hostname, interface) or None if parsing fails
        """
        if not description:
            return None

        # Try format: "hostname - interface" or "hostname-interface"
        patterns = [
            r'^(.+?)\s*-\s*(.+)$',  # hostname - interface (with spaces)
            r'^(.+?)[-_](.+)$',      # hostname-interface or hostname_interface
        ]

        for pattern in patterns:
            match = re.match(pattern, description.strip())
            if match:
                hostname = match.group(1).strip()
                interface = match.group(2).strip()
                return hostname, interface

        return None

    def find_device(self, hostname: str) -> Optional[any]:
        """
        Find a device in NetBox by hostname.

        Args:
            hostname: Device hostname

        Returns:
            NetBox device object or None
        """
        try:
            devices = list(self.nb.dcim.devices.filter(name=hostname))
            if devices:
                return devices[0]

            # Try case-insensitive search
            devices = list(self.nb.dcim.devices.filter(name__ic=hostname))
            if devices:
                return devices[0]

        except Exception as e:
            logger.error(f"Error finding device '{hostname}': {e}")

        return None

    def find_interface(self, device_id: int, interface_name: str) -> Optional[any]:
        """
        Find an interface on a device.

        Args:
            device_id: NetBox device ID
            interface_name: Interface name

        Returns:
            NetBox interface object or None
        """
        try:
            interfaces = list(self.nb.dcim.interfaces.filter(
                device_id=device_id,
                name=interface_name
            ))
            if interfaces:
                return interfaces[0]

            # Try case-insensitive search
            interfaces = list(self.nb.dcim.interfaces.filter(
                device_id=device_id,
                name__ic=interface_name
            ))
            if interfaces:
                return interfaces[0]

        except Exception as e:
            logger.error(f"Error finding interface '{interface_name}' on device {device_id}: {e}")

        return None

    def is_management_interface(self, interface_name: str, interface_description: str) -> bool:
        """
        Check if an interface is a management interface.

        Args:
            interface_name: Interface name to check
            interface_description: Interface description to check
        Returns:
            True if it's a management interface
        """
        mgmt_patterns = [
            'mgmt', 'management', 'mgt', 'manage',
            'oob', 'out-of-band', 'admin'
        ]
        interface_lower = interface_name.lower()
        description_lower = interface_description.lower() if interface_description else ""
        return any(pattern in interface_lower or pattern in description_lower for pattern in mgmt_patterns)

    def set_primary_ip(self, device: any, ip_address: any, dry_run: bool = False) -> bool:
        """
        Set an IP address as the primary IPv4 for a device.

        Args:
            device: NetBox device object
            ip_address: NetBox IP address object
            dry_run: If True, don't make changes

        Returns:
            True if successful, False otherwise
        """
        try:
            if dry_run:
                logger.info(
                    f"  [DRY RUN] Would set {ip_address.address} as primary IPv4 for {device.name}"
                )
                return True

            device.primary_ip4 = ip_address.id
            device.save()

            logger.info(
                f"  ✓ Set {ip_address.address} as primary IPv4 for {device.name}"
            )
            return True

        except Exception as e:
            logger.error(
                f"  ✗ Failed to set primary IPv4 for {device.name}: {e}"
            )
            return False

    def delete_ip_address(self, ip_address: any, dry_run: bool = False) -> bool:
        """
        Delete an IP address from NetBox.

        Args:
            ip_address: NetBox IP address object
            dry_run: If True, don't make changes

        Returns:
            True if successful, False otherwise
        """
        try:
            if dry_run:
                logger.info(
                    f"  [DRY RUN] Would delete {ip_address.address} (Description: '{ip_address.description}')"
                )
                return True

            ip_address.delete()

            logger.info(
                f"  🗑 Deleted {ip_address.address} (Description: '{ip_address.description}')"
            )
            return True

        except Exception as e:
            logger.error(
                f"  ✗ Failed to delete {ip_address.address}: {e}"
            )
            return False

    def get_unassigned_ips(self, vrf_id: Optional[int] = None) -> List:
        """
        Get all IP addresses without interface assignments.

        Args:
            vrf_id: Optional VRF ID to filter by

        Returns:
            List of unassigned IP address objects
        """
        try:
            # Fetch all IPs and filter for unassigned ones
            # NetBox API doesn't accept 'null' string for assigned_object_id
            filters = {}
            if vrf_id:
                filters['vrf_id'] = vrf_id

            all_ips = self.nb.ipam.ip_addresses.filter(**filters)
            # Filter for IPs without assigned_object_id
            unassigned_ips = [ip for ip in all_ips if not ip.assigned_object_id]
            return unassigned_ips
        except Exception as e:
            logger.error(f"Error fetching unassigned IPs: {e}")
            return []

    def associate_ip_to_interface(
        self,
        ip_address: any,
        interface: any,
        device: any,
        dry_run: bool = False
    ) -> bool:
        """
        Associate an IP address with an interface.

        Args:
            ip_address: NetBox IP address object
            interface: NetBox interface object
            device: NetBox device object
            dry_run: If True, don't make changes

        Returns:
            True if successful, False otherwise
        """
        try:
            if dry_run:
                logger.info(
                    f"[DRY RUN] Would associate {ip_address.address} "
                    f"with {interface.device.name}:{interface.name}"
                )
                # Check if it's a management interface
                if self.is_management_interface(interface.name, interface.description):
                    logger.info(
                        f"  [DRY RUN] Would set as primary IPv4 (management interface detected)"
                    )
                return True

            ip_address.assigned_object_type = "dcim.interface"
            ip_address.assigned_object_id = interface.id
            ip_address.save()

            logger.info(
                f"✓ Associated {ip_address.address} with "
                f"{interface.device.name}:{interface.name}"
            )

            # Check if it's a management interface and set as primary
            if self.is_management_interface(interface.name, interface.description):
                self.set_primary_ip(device, ip_address, dry_run)

            return True

        except Exception as e:
            logger.error(
                f"✗ Failed to associate {ip_address.address} with "
                f"{interface.device.name}:{interface.name}: {e}"
            )
            return False

    def process_unassigned_ips(
        self,
        dry_run: bool = False,
        vrf_id: Optional[int] = None,
        delete_failed: bool = True
    ) -> Dict[str, int]:
        """
        Process all unassigned IP addresses and associate them.

        Args:
            dry_run: If True, don't make changes
            vrf_id: Optional VRF ID to filter by
            delete_failed: If True, delete IPs that couldn't be assigned

        Returns:
            Dictionary with statistics
        """
        stats = {
            'total': 0,
            'processed': 0,
            'successful': 0,
            'failed': 0,
            'skipped': 0,
            'deleted': 0,
            'primary_set': 0
        }

        logger.info("Fetching unassigned IP addresses...")
        unassigned_ips = self.get_unassigned_ips(vrf_id=vrf_id)
        stats['total'] = len(unassigned_ips)

        logger.info(f"Found {stats['total']} unassigned IP addresses")

        if stats['total'] == 0:
            logger.info("No unassigned IP addresses found. Nothing to do.")
            return stats

        ips_to_delete = []

        for ip in unassigned_ips:
            logger.info(f"\nProcessing: {ip.address} - Description: '{ip.description}'")

            # Parse description
            parsed = self.parse_description(ip.description)
            if not parsed:
                logger.warning(
                    f"  ⊘ Skipped {ip.address}: Cannot parse description '{ip.description}'"
                )
                stats['skipped'] += 1
                if delete_failed:
                    ips_to_delete.append(ip)
                continue

            hostname, interface_name = parsed
            logger.info(f"  Parsed: Device='{hostname}', Interface='{interface_name}'")

            # Find device
            device = self.find_device(hostname)
            if not device:
                logger.warning(f"  ⊘ Skipped {ip.address}: Device '{hostname}' not found")
                stats['skipped'] += 1
                if delete_failed:
                    ips_to_delete.append(ip)
                continue

            logger.info(f"  Found device: {device.name} (ID: {device.id})")

            # Find interface
            interface = self.find_interface(device.id, interface_name)
            if not interface:
                logger.warning(
                    f"  ⊘ Skipped {ip.address}: Interface '{interface_name}' "
                    f"not found on device '{hostname}'"
                )
                stats['skipped'] += 1
                if delete_failed:
                    ips_to_delete.append(ip)
                continue

            logger.info(f"  Found interface: {interface.name}")

            # Associate IP to interface
            stats['processed'] += 1
            if self.associate_ip_to_interface(ip, interface, device, dry_run):
                stats['successful'] += 1
                # Track if primary IP was set (only for management interfaces)
                if self.is_management_interface(interface.name, interface.description):
                    stats['primary_set'] += 1
            else:
                stats['failed'] += 1
                if delete_failed:
                    ips_to_delete.append(ip)

        # Delete IPs that couldn't be assigned
        if delete_failed and ips_to_delete:
            logger.info(f"\n{'='*60}")
            logger.info(f"Deleting {len(ips_to_delete)} unassignable IP addresses...")
            logger.info(f"{'='*60}")
            for ip in ips_to_delete:
                if self.delete_ip_address(ip, dry_run):
                    stats['deleted'] += 1

        return stats

    def print_summary(self, stats: Dict[str, int], dry_run: bool = False):
        """Print summary of operations."""
        mode = "[DRY RUN] " if dry_run else ""

        print("\n" + "="*60)
        print(f"{mode}IP ADDRESS ASSOCIATION SUMMARY")
        print("="*60)
        print(f"Total unassigned IPs:    {stats['total']}")
        print(f"Processed:               {stats['processed']}")
        print(f"Successfully associated: {stats['successful']}")
        print(f"Set as primary IPv4:     {stats['primary_set']}")
        print(f"Failed:                  {stats['failed']}")
        print(f"Skipped:                 {stats['skipped']}")
        print(f"Deleted:                 {stats['deleted']}")
        print("="*60)


@click.command()
@click.option(
    '--url',
    default=lambda: os.getenv('NETBOX_URL', ''),
    help='NetBox URL (default: NETBOX_URL env var)'
)
@click.option(
    '--token',
    default=lambda: os.getenv('NETBOX_TOKEN', ''),
    help='NetBox API token (default: NETBOX_TOKEN env var)'
)
@click.option(
    '--no-verify-ssl',
    is_flag=True,
    help='Disable SSL certificate verification'
)
@click.option(
    '--dry-run',
    is_flag=True,
    help='Show what would be done without making changes'
)
@click.option(
    '--vrf-id',
    type=int,
    help='Only process IPs in specific VRF (by ID)'
)
@click.option(
    '--debug',
    is_flag=True,
    help='Enable debug logging'
)
@click.option(
    '--no-delete',
    is_flag=True,
    help='Do not delete IPs that could not be assigned (default: delete them)'
)
def main(url, token, no_verify_ssl, dry_run, vrf_id, debug, no_delete):
    """Associate unassigned NetBox IP addresses to interfaces based on description.

    Management interfaces (mgmt, management, etc.) will be set as primary IPv4.
    IPs that cannot be assigned will be deleted unless --no-delete is specified.
    """

    # Set logging level
    if debug:
        logger.setLevel(logging.DEBUG)

    # Validate required arguments
    if not url:
        logger.error("NetBox URL is required. Use --url or set NETBOX_URL environment variable")
        sys.exit(1)

    if not token:
        logger.error("NetBox token is required. Use --token or set NETBOX_TOKEN environment variable")
        sys.exit(1)

    # Initialize associator
    try:
        associator = NetBoxIPAssociator(
            netbox_url=url,
            netbox_token=token,
            verify_ssl=False
        )
    except Exception as e:
        logger.error(f"Failed to connect to NetBox: {e}")
        sys.exit(1)

    # Process unassigned IPs
    if dry_run:
        logger.info("Running in DRY RUN mode - no changes will be made")

    if not no_delete:
        logger.info("Unassignable IPs will be deleted (use --no-delete to keep them)")

    stats = associator.process_unassigned_ips(
        dry_run=dry_run,
        vrf_id=vrf_id,
        delete_failed=not no_delete
    )

    # Print summary
    associator.print_summary(stats, dry_run=dry_run)

    # Exit with appropriate code
    if stats['failed'] > 0:
        sys.exit(1)
    sys.exit(0)


if __name__ == '__main__':
    main()

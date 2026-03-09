#!/usr/bin/env python3
"""
NetBox Primary IP Assignment Script

This script finds devices without a primary IPv4 address and automatically
assigns one based on management interface detection.

Requirements:
    - pynetbox
    - click
    - python-dotenv (optional, for loading environment variables)

Usage:
    python3 set_primary_ips.py --url https://netbox.example.com --token YOUR_TOKEN

    Or set environment variables:
    export NETBOX_URL="https://netbox.example.com"
    export NETBOX_TOKEN="YOUR_TOKEN"
    python3 set_primary_ips.py
"""

import os
import sys
from typing import Optional, List, Dict
import logging

import click
import pynetbox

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


class NetBoxPrimaryIPSetter:
    """Handles setting primary IP addresses for devices in NetBox."""

    def __init__(self, netbox_url: str, netbox_token: str, verify_ssl: bool = True):
        """
        Initialize NetBox connection.

        Args:
            netbox_url: NetBox instance URL
            netbox_token: NetBox API token
            verify_ssl: Whether to verify SSL certificates
        """
        self.nb = pynetbox.api(netbox_url, token=netbox_token)
        if not verify_ssl:
            self.nb.http_session.verify = False

        logger.info(f"Connected to NetBox at {netbox_url}")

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

    def get_devices_without_primary_ip(self, site_id: Optional[int] = None) -> List:
        """
        Get all devices without a primary IPv4 address.

        Args:
            site_id: Optional site ID to filter by

        Returns:
            List of device objects without primary IPv4
        """
        try:
            filters = {}
            if site_id:
                filters['site_id'] = site_id

            all_devices = self.nb.dcim.devices.filter(**filters)
            # Filter for devices without primary_ip4
            devices_without_primary = [device for device in all_devices if not device.primary_ip4]
            return devices_without_primary
        except Exception as e:
            logger.error(f"Error fetching devices: {e}")
            return []

    def get_device_interfaces(self, device_id: int) -> List:
        """
        Get all interfaces for a device.

        Args:
            device_id: NetBox device ID

        Returns:
            List of interface objects
        """
        try:
            interfaces = list(self.nb.dcim.interfaces.filter(device_id=device_id))
            return interfaces
        except Exception as e:
            logger.error(f"Error fetching interfaces for device {device_id}: {e}")
            return []

    def get_interface_ips(self, interface_id: int) -> List:
        """
        Get all IP addresses assigned to an interface.

        Args:
            interface_id: NetBox interface ID

        Returns:
            List of IP address objects
        """
        try:
            # Get IPs assigned to this interface
            ips = list(self.nb.ipam.ip_addresses.filter(
                assigned_object_type='dcim.interface',
                assigned_object_id=interface_id
            ))
            # Filter for IPv4 addresses only
            ipv4_ips = [ip for ip in ips if ':' not in ip.address]
            return ipv4_ips
        except Exception as e:
            logger.error(f"Error fetching IPs for interface {interface_id}: {e}")
            return []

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

    def process_device(self, device: any, dry_run: bool = False) -> Dict[str, any]:
        """
        Process a single device to find and set its primary IP.

        Args:
            device: NetBox device object
            dry_run: If True, don't make changes

        Returns:
            Dictionary with result information
        """
        result = {
            'device_name': device.name,
            'success': False,
            'primary_ip_set': False,
            'interface_name': None,
            'ip_address': None,
            'message': None
        }

        logger.info(f"\nProcessing device: {device.name} (ID: {device.id})")

        # Get all interfaces for this device
        interfaces = self.get_device_interfaces(device.id)

        if not interfaces:
            result['message'] = "No interfaces found"
            logger.warning(f"  ⊘ No interfaces found for {device.name}")
            return result

        logger.info(f"  Found {len(interfaces)} interfaces")

        # Look for management interfaces
        management_ips = []

        for interface in interfaces:
            logger.debug(f"  Checking interface: {interface.name} (Description: '{interface.description}')")

            if self.is_management_interface(interface.name, interface.description):
                logger.info(f"  ✓ Management interface detected: {interface.name}")

                # Get IPs for this interface
                ips = self.get_interface_ips(interface.id)

                if ips:
                    for ip in ips:
                        management_ips.append({
                            'interface': interface,
                            'ip': ip
                        })
                        logger.info(f"    Found IP: {ip.address}")

        if not management_ips:
            logger.warning(f"  ⊘ No management interfaces with IPs found for {device.name}")
            logger.info(f"  Checking for loopback1080 interface...")

            # Look for loopback1080 interface
            loopback_ips = []
            for interface in interfaces:
                if interface.name.lower() == 'loopback1080':
                    logger.info(f"  ✓ Found loopback1080 interface")

                    # Get IPs for this interface
                    ips = self.get_interface_ips(interface.id)

                    if ips:
                        for ip in ips:
                            loopback_ips.append({
                                'interface': interface,
                                'ip': ip
                            })
                            logger.info(f"    Found IP: {ip.address}")

            if not loopback_ips:
                result['message'] = "No management interfaces or loopback1080 with IPs found"
                logger.warning(f"  ⊘ No loopback1080 interface with IPs found for {device.name}")
                return result

            # Use the first loopback1080 IP found
            selected = loopback_ips[0]
        else:
            # Use the first management IP found
            selected = management_ips[0]
        interface = selected['interface']
        ip = selected['ip']

        logger.info(f"  Selected: {interface.name} - {ip.address}")

        # Set as primary IP
        if self.set_primary_ip(device, ip, dry_run):
            result['success'] = True
            result['primary_ip_set'] = True
            result['interface_name'] = interface.name
            result['ip_address'] = ip.address
            result['message'] = "Primary IP set successfully"
        else:
            result['message'] = "Failed to set primary IP"

        return result

    def process_all_devices(
        self,
        dry_run: bool = False,
        site_id: Optional[int] = None
    ) -> Dict[str, int]:
        """
        Process all devices without primary IP addresses.

        Args:
            dry_run: If True, don't make changes
            site_id: Optional site ID to filter by

        Returns:
            Dictionary with statistics
        """
        stats = {
            'total': 0,
            'processed': 0,
            'successful': 0,
            'failed': 0,
            'no_management_interface': 0
        }

        logger.info("Fetching devices without primary IPv4...")
        devices = self.get_devices_without_primary_ip(site_id=site_id)
        stats['total'] = len(devices)

        logger.info(f"Found {stats['total']} devices without primary IPv4")

        if stats['total'] == 0:
            logger.info("No devices without primary IPv4 found. Nothing to do.")
            return stats

        for device in devices:
            result = self.process_device(device, dry_run)

            if result['primary_ip_set']:
                stats['successful'] += 1
                stats['processed'] += 1
            elif result['message'] == "No management interfaces with IPs found":
                stats['no_management_interface'] += 1
            else:
                stats['failed'] += 1

        return stats

    def print_summary(self, stats: Dict[str, int], dry_run: bool = False):
        """Print summary of operations."""
        mode = "[DRY RUN] " if dry_run else ""

        print("\n" + "="*60)
        print(f"{mode}PRIMARY IP ASSIGNMENT SUMMARY")
        print("="*60)
        print(f"Devices without primary IPv4:     {stats['total']}")
        print(f"Successfully set primary IP:      {stats['successful']}")
        print(f"Failed to set:                    {stats['failed']}")
        print(f"No management interface found:    {stats['no_management_interface']}")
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
    '--site-id',
    type=int,
    help='Only process devices in specific site (by ID)'
)
@click.option(
    '--debug',
    is_flag=True,
    help='Enable debug logging'
)
def main(url, token, no_verify_ssl, dry_run, site_id, debug):
    """Set primary IPv4 for devices based on management interface detection.

    This script finds all devices without a primary IPv4 address and checks
    their interfaces for management indicators (mgmt, management, etc.).
    When found, it assigns the IP from that interface as the primary IPv4.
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

    # Initialize setter
    try:
        setter = NetBoxPrimaryIPSetter(
            netbox_url=url,
            netbox_token=token,
            verify_ssl=not no_verify_ssl
        )
    except Exception as e:
        logger.error(f"Failed to connect to NetBox: {e}")
        sys.exit(1)

    # Process devices
    if dry_run:
        logger.info("Running in DRY RUN mode - no changes will be made")

    stats = setter.process_all_devices(
        dry_run=dry_run,
        site_id=site_id
    )

    # Print summary
    setter.print_summary(stats, dry_run=dry_run)

    # Exit with appropriate code
    if stats['failed'] > 0:
        sys.exit(1)
    sys.exit(0)


if __name__ == '__main__':
    main()

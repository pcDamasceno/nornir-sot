#!/usr/bin/env python3
"""
NetBox BGP Tag Assignment Script

For each IP in the provided list, queries NetBox to find the device that owns it.
If found, adds the 'bgp' tag to the device.
Prints a report of IP -> Device (or "not found").

Usage:
    python3 tag_bgp_by_ip.py --ip-file ips.txt
    python3 tag_bgp_by_ip.py --ip-file ips.txt --dry-run

    Or set environment variables:
    export NETBOX_URL="https://netbox.example.com"
    export NETBOX_TOKEN="YOUR_TOKEN"
"""

import os
import sys
from typing import Optional, List, Tuple
import logging

import click
import pynetbox

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Width constants for the report table
COL_IP = 20
COL_DEVICE = 35
COL_STATUS = 20


class BGPTagger:
    """Finds devices by IP and tags them with 'bgp' in NetBox."""

    BGP_TAG_SLUG = "bgp"
    BGP_TAG_NAME = "bgp"

    def __init__(self, netbox_url: str, netbox_token: str, verify_ssl: bool = True):
        self.nb = pynetbox.api(netbox_url, token=netbox_token)
        if not verify_ssl:
            self.nb.http_session.verify = False
        logger.info(f"Connected to NetBox at {netbox_url}")

    # ------------------------------------------------------------------
    # Tag helpers
    # ------------------------------------------------------------------

    def get_or_create_bgp_tag(self) -> Optional[object]:
        """Return the 'bgp' tag object, creating it if it doesn't exist."""
        try:
            tag = self.nb.extras.tags.get(slug=self.BGP_TAG_SLUG)
            if tag:
                logger.debug(f"Found existing tag: {tag.name} (id={tag.id})")
                return tag

            # Create the tag
            tag = self.nb.extras.tags.create({
                "name": self.BGP_TAG_NAME,
                "slug": self.BGP_TAG_SLUG,
                "color": "00bcd4",
            })
            logger.info(f"Created new tag '{self.BGP_TAG_NAME}' (id={tag.id})")
            return tag
        except Exception as e:
            logger.error(f"Error getting/creating 'bgp' tag: {e}")
            return None

    # ------------------------------------------------------------------
    # IP / device lookup
    # ------------------------------------------------------------------

    def find_device_by_ip(self, ip_str: str) -> Optional[object]:
        """
        Find the device that owns *ip_str* (e.g. '10.79.1.25').

        Strategy:
          1. Search IPAM for the address (with or without prefix length).
          2. Check whether it is assigned to a dcim.interface whose device
             we can resolve.
          3. If no direct assignment exists, check whether the IP matches
             any device's primary_ip4 / primary_ip6.
        """
        try:
            # NetBox stores IPs with prefix length; try both forms so the
            # search finds them regardless of mask.
            ip_records = list(self.nb.ipam.ip_addresses.filter(address=ip_str))
            if not ip_records:
                # Try without mask – sometimes the filter works better this way
                ip_records = list(self.nb.ipam.ip_addresses.filter(q=ip_str))

            for ip_record in ip_records:
                # Only keep records whose address starts with the given IP
                # (avoids false positives from the free-text 'q' filter)
                if not ip_record.address.split('/')[0] == ip_str:
                    continue

                # Case 1 – assigned to a dcim.interface
                if (
                    ip_record.assigned_object_type == 'dcim.interface'
                    and ip_record.assigned_object_id
                ):
                    try:
                        iface = self.nb.dcim.interfaces.get(ip_record.assigned_object_id)
                        if iface and iface.device:
                            device = self.nb.dcim.devices.get(iface.device.id)
                            if device:
                                return device
                    except Exception as e:
                        logger.debug(f"Interface lookup failed for {ip_str}: {e}")

                # Case 2 – assigned to a vm.interface
                if (
                    ip_record.assigned_object_type == 'virtualization.vminterface'
                    and ip_record.assigned_object_id
                ):
                    # We care only about physical devices here; skip VMs
                    continue

            # Case 3 – check primary_ip4 on devices
            devices = list(self.nb.dcim.devices.filter(primary_ip=ip_str))
            for device in devices:
                if device.primary_ip4 and device.primary_ip4.address.split('/')[0] == ip_str:
                    return device

            return None

        except Exception as e:
            logger.error(f"Error looking up IP {ip_str}: {e}")
            return None

    # ------------------------------------------------------------------
    # Tag assignment
    # ------------------------------------------------------------------

    def add_bgp_tag_to_device(self, device: object, dry_run: bool = False) -> bool:
        """Add the 'bgp' tag to *device*. Returns True on success."""
        try:
            current_tags = [t.id for t in device.tags] if device.tags else []
            bgp_tag = self.get_or_create_bgp_tag()
            if bgp_tag is None:
                return False

            if bgp_tag.id in current_tags:
                logger.info(f"  Tag 'bgp' already present on {device.name}")
                return True

            if dry_run:
                logger.info(f"  [DRY RUN] Would add 'bgp' tag to {device.name}")
                return True

            new_tags = current_tags + [bgp_tag.id]
            device.tags = new_tags
            device.save()
            logger.info(f"  ✓ Added 'bgp' tag to {device.name}")
            return True

        except Exception as e:
            logger.error(f"  ✗ Failed to add 'bgp' tag to {device.name}: {e}")
            return False

    # ------------------------------------------------------------------
    # Main processing
    # ------------------------------------------------------------------

    def process_ip_list(
        self,
        ip_list: List[str],
        dry_run: bool = False,
    ) -> List[Tuple[str, str, str]]:
        """
        Process every IP.

        Returns a list of (ip, device_name, status) tuples where status is
        one of: 'tagged', 'already_tagged', 'not found', 'error'.
        """
        results: List[Tuple[str, str, str]] = []

        for ip in ip_list:
            ip = ip.strip()
            if not ip:
                continue

            logger.info(f"Looking up IP: {ip}")
            device = self.find_device_by_ip(ip)

            if device is None:
                logger.warning(f"  No device found for {ip}")
                results.append((ip, "not found", "not found"))
                continue

            logger.info(f"  Found device: {device.name}")

            # Check whether tag is already present
            current_tag_slugs = [t.slug for t in device.tags] if device.tags else []
            already_tagged = self.BGP_TAG_SLUG in current_tag_slugs

            success = self.add_bgp_tag_to_device(device, dry_run=dry_run)
            if success:
                status = "already_tagged" if already_tagged else ("tagged (dry-run)" if dry_run else "tagged")
            else:
                status = "error"

            results.append((ip, device.name, status))

        return results

    # ------------------------------------------------------------------
    # Report
    # ------------------------------------------------------------------

    @staticmethod
    def print_report(results: List[Tuple[str, str, str]], dry_run: bool = False):
        mode = "[DRY RUN] " if dry_run else ""
        sep = "-" * (COL_IP + COL_DEVICE + COL_STATUS + 6)
        header = (
            f"{'IP':<{COL_IP}} {'DEVICE':<{COL_DEVICE}} {'STATUS':<{COL_STATUS}}"
        )

        print()
        print("=" * len(sep))
        print(f"{mode}BGP TAG ASSIGNMENT REPORT")
        print("=" * len(sep))
        print(header)
        print(sep)
        for ip, device, status in results:
            print(f"{ip:<{COL_IP}} {device:<{COL_DEVICE}} {status:<{COL_STATUS}}")
        print(sep)

        total = len(results)
        tagged = sum(1 for _, _, s in results if "tagged" in s)
        not_found = sum(1 for _, _, s in results if s == "not found")
        errors = sum(1 for _, _, s in results if s == "error")

        print(f"Total IPs:      {total}")
        print(f"Tagged/updated: {tagged}")
        print(f"Not found:      {not_found}")
        print(f"Errors:         {errors}")
        print("=" * len(sep))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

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
    '--ip-file',
    type=click.Path(exists=True, readable=True),
    default=None,
    help='Path to a plain-text file with one IP per line'
)
@click.option(
    '--ip',
    'ip_list',
    multiple=True,
    help='Individual IP address(es) to process (repeatable)'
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
    '--debug',
    is_flag=True,
    help='Enable debug logging'
)
def main(url, token, ip_file, ip_list, no_verify_ssl, dry_run, debug):
    """Find devices by IP and tag them with 'bgp' in NetBox.

    Provide IPs via --ip-file (one per line) and/or one or more --ip flags.
    """
    if debug:
        logging.getLogger().setLevel(logging.DEBUG)

    if not url:
        logger.error("NetBox URL is required. Use --url or set NETBOX_URL environment variable")
        sys.exit(1)
    if not token:
        logger.error("NetBox token is required. Use --token or set NETBOX_TOKEN environment variable")
        sys.exit(1)

    # Collect IPs
    ips: List[str] = list(ip_list)
    if ip_file:
        with open(ip_file) as f:
            ips.extend(line.strip() for line in f if line.strip())

    if not ips:
        logger.error("No IP addresses provided. Use --ip-file or --ip.")
        sys.exit(1)

    try:
        tagger = BGPTagger(
            netbox_url=url,
            netbox_token=token,
            verify_ssl=not no_verify_ssl,
        )
    except Exception as e:
        logger.error(f"Failed to connect to NetBox: {e}")
        sys.exit(1)

    if dry_run:
        logger.info("Running in DRY RUN mode – no changes will be made")

    results = tagger.process_ip_list(ips, dry_run=dry_run)
    BGPTagger.print_report(results, dry_run=dry_run)

    if any(s == "error" for _, _, s in results):
        sys.exit(1)
    sys.exit(0)


if __name__ == '__main__':
    main()

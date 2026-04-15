#!/usr/bin/env python3
"""
NetBox Site Assignment Script

Queries all sites and all devices whose name starts with 'R'.
For each device, checks if any site name matches device.name[1:4].
If a match is found, updates the device's site to that site and adds the 'AP' tag.

Usage:
    python3 assign_site_by_name.py
    python3 assign_site_by_name.py --dry-run
    python3 assign_site_by_name.py --url https://netbox.example.com --token YOUR_TOKEN
"""

import os
import sys
from typing import List, Tuple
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

COL_DEVICE = 35
COL_SITE_CODE = 12
COL_MATCHED_SITE = 30
COL_STATUS = 20


class SiteAssigner:
    """Assigns sites to devices based on device name substring matching."""

    AP_TAG_SLUG = "ap"
    AP_TAG_NAME = "AP"

    def __init__(self, netbox_url: str, netbox_token: str, verify_ssl: bool = True):
        self.nb = pynetbox.api(netbox_url, token=netbox_token)
        if not verify_ssl:
            self.nb.http_session.verify = False
        logger.info(f"Connected to NetBox at {netbox_url}")

    def get_all_sites(self) -> dict:
        """Return a dict mapping site name (uppercase) -> site object."""
        sites = {}
        for site in self.nb.dcim.sites.all():
            sites[site.name.upper()] = site
        logger.info(f"Fetched {len(sites)} sites")
        return sites

    def get_or_create_ap_tag(self):
        """Return the 'AP' tag object, creating it if it doesn't exist."""
        try:
            tag = self.nb.extras.tags.get(slug=self.AP_TAG_SLUG)
            if tag:
                logger.debug(f"Found existing tag: {tag.name} (id={tag.id})")
                return tag
            tag = self.nb.extras.tags.create({
                "name": self.AP_TAG_NAME,
                "slug": self.AP_TAG_SLUG,
                "color": "4caf50",
            })
            logger.info(f"Created new tag '{self.AP_TAG_NAME}' (id={tag.id})")
            return tag
        except Exception as e:
            logger.error(f"Error getting/creating 'AP' tag: {e}")
            return None

    def add_ap_tag_to_device(self, device, dry_run: bool = False) -> bool:
        """Add the 'AP' tag to a device. Returns True on success."""
        try:
            current_tags = [t.id for t in device.tags] if device.tags else []
            ap_tag = self.get_or_create_ap_tag()
            if ap_tag is None:
                return False
            if ap_tag.id in current_tags:
                logger.info(f"  Tag 'AP' already present on {device.name}")
                return True
            if dry_run:
                logger.info(f"  [DRY RUN] Would add 'AP' tag to {device.name}")
                return True
            new_tags = current_tags + [ap_tag.id]
            device.tags = new_tags
            device.save()
            logger.info(f"  ✓ Added 'AP' tag to {device.name}")
            return True
        except Exception as e:
            logger.error(f"  ✗ Failed to add 'AP' tag to {device.name}: {e}")
            return False

    def get_r_devices(self) -> list:
        """Return all devices whose name starts with 'R'."""
        devices = list(self.nb.dcim.devices.filter(name__isw="R"))
        logger.info(f"Fetched {len(devices)} devices starting with 'R'")
        return devices

    def process(self, dry_run: bool = False) -> List[Tuple[str, str, str, str]]:
        """
        Match devices to sites and update assignments.

        Returns list of (device_name, site_code, matched_site, status) tuples.
        """
        sites = self.get_all_sites()
        devices = self.get_r_devices()
        results: List[Tuple[str, str, str, str]] = []

        for device in devices:
            name = device.name
            if len(name) < 4:
                logger.debug(f"Skipping {name}: name too short")
                results.append((name, name[1:4] if len(name) > 1 else "", "", "skipped (name too short)"))
                continue

            site_code = name[1:4].upper()

            if site_code not in sites:
                logger.debug(f"No site match for {name} (code={site_code})")
                results.append((name, site_code, "", "no matching site"))
                continue

            matched_site = sites[site_code]

            # Check if already assigned to the correct site
            already_correct = device.site and device.site.id == matched_site.id

            if already_correct:
                logger.info(f"  {name} already assigned to site {matched_site.name}")
                self.add_ap_tag_to_device(device, dry_run=dry_run)
                results.append((name, site_code, matched_site.name, "already correct (tag checked)"))
                continue

            old_site = device.site.name if device.site else "None"

            if dry_run:
                logger.info(f"  [DRY RUN] Would assign {name} to site {matched_site.name} (was: {old_site})")
                self.add_ap_tag_to_device(device, dry_run=dry_run)
                results.append((name, site_code, matched_site.name, "would update (dry-run)"))
                continue

            try:
                device.site = matched_site.id
                device.save()
                logger.info(f"  ✓ Assigned {name} to site {matched_site.name} (was: {old_site})")
                self.add_ap_tag_to_device(device, dry_run=dry_run)
                results.append((name, site_code, matched_site.name, "updated + tagged"))
            except Exception as e:
                logger.error(f"  ✗ Failed to update {name}: {e}")
                results.append((name, site_code, matched_site.name, "error"))

        return results

    @staticmethod
    def print_report(results: List[Tuple[str, str, str, str]], dry_run: bool = False):
        mode = "[DRY RUN] " if dry_run else ""
        sep = "-" * (COL_DEVICE + COL_SITE_CODE + COL_MATCHED_SITE + COL_STATUS + 9)
        header = (
            f"{'DEVICE':<{COL_DEVICE}} {'CODE':<{COL_SITE_CODE}} "
            f"{'MATCHED SITE':<{COL_MATCHED_SITE}} {'STATUS':<{COL_STATUS}}"
        )

        print()
        print("=" * len(sep))
        print(f"{mode}SITE ASSIGNMENT REPORT")
        print("=" * len(sep))
        print(header)
        print(sep)
        for device, code, site, status in results:
            print(f"{device:<{COL_DEVICE}} {code:<{COL_SITE_CODE}} {site:<{COL_MATCHED_SITE}} {status:<{COL_STATUS}}")
        print(sep)

        total = len(results)
        updated = sum(1 for _, _, _, s in results if s == "updated" or "dry-run" in s)
        already = sum(1 for _, _, _, s in results if s == "already correct")
        no_match = sum(1 for _, _, _, s in results if s == "no matching site")
        errors = sum(1 for _, _, _, s in results if s == "error")

        print(f"Total devices:    {total}")
        print(f"Updated:          {updated}")
        print(f"Already correct:  {already}")
        print(f"No matching site: {no_match}")
        print(f"Errors:           {errors}")
        print("=" * len(sep))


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
    '--debug',
    is_flag=True,
    help='Enable debug logging'
)
def main(url, token, no_verify_ssl, dry_run, debug):
    """Assign sites to 'R*' devices based on device_name[1:4] matching a site name."""
    if debug:
        logging.getLogger().setLevel(logging.DEBUG)

    if not url:
        logger.error("NetBox URL is required. Use --url or set NETBOX_URL environment variable")
        sys.exit(1)
    if not token:
        logger.error("NetBox token is required. Use --token or set NETBOX_TOKEN environment variable")
        sys.exit(1)

    try:
        assigner = SiteAssigner(
            netbox_url=url,
            netbox_token=token,
            verify_ssl=not no_verify_ssl,
        )
    except Exception as e:
        logger.error(f"Failed to connect to NetBox: {e}")
        sys.exit(1)

    if dry_run:
        logger.info("Running in DRY RUN mode – no changes will be made")

    results = assigner.process(dry_run=dry_run)
    SiteAssigner.print_report(results, dry_run=dry_run)

    if any(s == "error" for _, _, _, s in results):
        sys.exit(1)
    sys.exit(0)


if __name__ == '__main__':
    main()

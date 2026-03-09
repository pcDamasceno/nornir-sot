#!/usr/bin/env python3
"""
VRF Information Gathering Script

Collects VRF information (names, RD, route targets) from multi-vendor routers
(IOS, IOS-XE, IOS-XR, NX-OS) using async scrapli and TextFSM parsing.

Supports:
- JSON export of VRF data
- NetBox integration (create/update VRFs and route-targets)
- Multi-vendor command execution
- Error logging to file
"""

import asyncio
import json
import logging
import os
import sys
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Any, Tuple
from contextlib import asynccontextmanager
import getpass
from rich import print

import click

try:
    from scrapli.driver.core import (
        AsyncIOSXEDriver,
        AsyncIOSXRDriver,
        AsyncNXOSDriver,
    )
    from scrapli.exceptions import ScrapliException
except ImportError:
    print("Error: scrapli is required. Install it with: pip install scrapli[asyncssh]")
    sys.exit(1)

try:
    import httpx
except ImportError:
    print("Error: httpx is required. Install it with: pip install httpx")
    sys.exit(1)

try:
    import yaml
except ImportError:
    print("Error: pyyaml is required. Install it with: pip install pyyaml")
    sys.exit(1)


# ============================================================================
# Logging Configuration
# ============================================================================

# Console logger
console_logger = logging.getLogger("vrf_gatherer")
console_logger.setLevel(logging.INFO)
console_handler = logging.StreamHandler()
console_handler.setFormatter(logging.Formatter('%(levelname)s: %(message)s'))
console_logger.addHandler(console_handler)

# Error file logger
error_logger = logging.getLogger("vrf_errors")
error_logger.setLevel(logging.ERROR)


def setup_error_logging(log_file: str):
    """Setup error logging to file."""
    file_handler = logging.FileHandler(log_file, mode='a')
    file_handler.setFormatter(
        logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    )
    error_logger.addHandler(file_handler)


# ============================================================================
# Platform Configuration
# ============================================================================

PLATFORM_DRIVERS = {
    "cisco_iosxe": AsyncIOSXEDriver,
    "cisco_ios": AsyncIOSXEDriver,  # IOS uses same driver as IOS-XE
    "cisco_iosxr": AsyncIOSXRDriver,
    "cisco_nxos": AsyncNXOSDriver,
}

VRF_COMMANDS = {
    "cisco_iosxe": "show vrf detail",
    "cisco_ios": "show vrf detail",
    "cisco_iosxr": "show vrf detail",
    "cisco_nxos": "show vrf detail",
}


# ============================================================================
# VRF Data Models
# ============================================================================

def normalize_vrf_name(name: str) -> str:
    """Normalize VRF name by stripping whitespace, removing commas, and converting to lowercase."""
    if not name:
        return ""
    # Remove commas, strip whitespace, convert to lowercase
    return name.replace(',', '').strip().lower()


def normalize_rd(rd: str) -> Optional[str]:
    """Normalize Route Distinguisher by removing semicolons and stripping whitespace."""
    if not rd:
        return None
    # Remove semicolons, strip whitespace
    cleaned = rd.replace(';', '').strip()
    # Return None for unset values
    if cleaned.lower() in ['<not set>', 'not set', '0:0', '']:
        return None
    return cleaned


class VRFInfo:
    """VRF information data model."""

    def __init__(self, name: str, rd: Optional[str] = None):
        self.name = normalize_vrf_name(name)
        self.rd = normalize_rd(rd) if rd else None
        self.import_targets: List[str] = []
        self.export_targets: List[str] = []

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            "name": self.name,
            "rd": self.rd,
            "import_targets": self.import_targets,
            "export_targets": self.export_targets,
        }


class DeviceVRFResult:
    """Result of VRF collection from a device."""

    def __init__(self, device_name: str, platform: str):
        self.device_name = device_name
        self.platform = platform
        self.vrfs: List[VRFInfo] = []
        self.success = True
        self.error: Optional[str] = None
        self.timestamp = datetime.now().isoformat()

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            "device_name": self.device_name,
            "platform": self.platform,
            "success": self.success,
            "error": self.error,
            "timestamp": self.timestamp,
            "vrfs": [vrf.to_dict() for vrf in self.vrfs],
        }


# ============================================================================
# Scrapli Connection Management
# ============================================================================

@asynccontextmanager
async def connect_device(hostname: str, platform: str, username: str, password: str,
                        port: int = 22, timeout: int = 30):
    """
    Async context manager for device connections.

    Args:
        hostname: Device hostname or IP
        platform: Platform type (cisco_iosxe, cisco_iosxr, cisco_nxos)
        username: SSH username
        password: SSH password
        port: SSH port (default: 22)
        timeout: Connection timeout (default: 30)

    Yields:
        Connected scrapli driver instance
    """
    driver_class = PLATFORM_DRIVERS.get(platform)
    if not driver_class:
        raise ValueError(f"Unsupported platform: {platform}")

    conn_params = {
        "host": hostname,
        "auth_username": username,
        "auth_password": password,
        "auth_strict_key": False,
        "port": port,
        "timeout_socket": timeout,
        "timeout_transport": timeout,
        "transport": "asyncssh",
    }

    conn = driver_class(**conn_params)

    try:
        await conn.open()
        console_logger.debug(f"Connected to {hostname}")
        yield conn
    finally:
        await conn.close()
        console_logger.debug(f"Disconnected from {hostname}")


# ============================================================================
# TextFSM Parsing
# ============================================================================

def parse_vrf_textfsm(output: str, platform: str) -> List[VRFInfo]:
    """
    Parse VRF output using TextFSM (via scrapli's built-in parsing).

    Note: This function processes the already-parsed TextFSM output.
    Scrapli uses ntc-templates for TextFSM parsing.

    Args:
        output: Raw or parsed command output
        platform: Platform type

    Returns:
        List of VRFInfo objects
    """
    vrfs: Dict[str, VRFInfo] = {}

    # If output is already a list (TextFSM parsed), process it
    if isinstance(output, list):
        return parse_textfsm_list(output, platform)

    # Otherwise, parse raw text manually
    return parse_raw_vrf_output(output, platform)


def parse_textfsm_list(parsed_data: List[Dict], platform: str) -> List[VRFInfo]:
    """
    Parse TextFSM-parsed data into VRFInfo objects.

    Args:
        parsed_data: List of dictionaries from TextFSM parsing
        platform: Platform type

    Returns:
        List of VRFInfo objects
    """
    vrfs: Dict[str, VRFInfo] = {}
    print(parsed_data)

    for entry in parsed_data:
        vrf_name_raw = entry.get('vrf', entry.get('name', '')).strip()
        vrf_name = normalize_vrf_name(vrf_name_raw)
        if not vrf_name or vrf_name in ['', 'default']:
            continue

        if vrf_name not in vrfs:
            rd_raw = entry.get('rd', entry.get('route_distinguisher', '')).strip()
            vrfs[vrf_name] = VRFInfo(name=vrf_name, rd=rd_raw)

        # Extract route targets
        # TextFSM templates may have different field names
        for field in ['import_rt', 'route_target_import', 'import_targets']:
            if field in entry and entry[field]:
                rt_value = entry[field]
                if isinstance(rt_value, list):
                    vrfs[vrf_name].import_targets.extend(rt_value)
                else:
                    vrfs[vrf_name].import_targets.append(str(rt_value))

        for field in ['export_rt', 'route_target_export', 'export_targets']:
            if field in entry and entry[field]:
                rt_value = entry[field]
                if isinstance(rt_value, list):
                    vrfs[vrf_name].export_targets.extend(rt_value)
                else:
                    vrfs[vrf_name].export_targets.append(str(rt_value))

    return list(vrfs.values())


def parse_raw_vrf_output(output: str, platform: str) -> List[VRFInfo]:
    """
    Parse raw VRF output text manually using regex patterns.
    Fallback when TextFSM parsing is not available.

    Args:
        output: Raw command output
        platform: Platform type

    Returns:
        List of VRFInfo objects
    """
    vrfs: Dict[str, VRFInfo] = {}
    current_vrf = None

    # Platform-specific parsing
    if platform in ["cisco_iosxe", "cisco_ios"]:
        return parse_ios_vrf(output)
    elif platform == "cisco_iosxr":
        return parse_iosxr_vrf(output)
    elif platform == "cisco_nxos":
        return parse_nxos_vrf(output)

    return list(vrfs.values())


def parse_ios_vrf(output: str) -> List[VRFInfo]:
    """Parse IOS/IOS-XE 'show ip vrf detail' output."""
    vrfs: Dict[str, VRFInfo] = {}
    current_vrf = None

    for line in output.split('\n'):
        line = line.strip()

        # VRF name line: "VRF <name>; default RD <rd>;"
        vrf_match = re.match(r'VRF\s+(\S+).*?(?:RD|default RD)\s+(\S+)', line, re.IGNORECASE)
        if vrf_match:
            vrf_name_raw = vrf_match.group(1)
            vrf_name = normalize_vrf_name(vrf_name_raw)
            rd = vrf_match.group(2)
            if vrf_name != 'default':
                current_vrf = VRFInfo(name=vrf_name, rd=rd if rd not in ['<not set>', 'not set', '0:0'] else None)
                vrfs[vrf_name] = current_vrf
            continue

        # Route target lines
        if current_vrf:
            # Import: "route-target import 65000:100"
            import_match = re.search(r'route-target\s+import\s+(\d+:\d+)', line, re.IGNORECASE)
            if import_match:
                rt = import_match.group(1)
                if rt not in current_vrf.import_targets:
                    current_vrf.import_targets.append(rt)

            # Export: "route-target export 65000:100"
            export_match = re.search(r'route-target\s+export\s+(\d+:\d+)', line, re.IGNORECASE)
            if export_match:
                rt = export_match.group(1)
                if rt not in current_vrf.export_targets:
                    current_vrf.export_targets.append(rt)

            # Both: "route-target both 65000:100"
            both_match = re.search(r'route-target\s+both\s+(\d+:\d+)', line, re.IGNORECASE)
            if both_match:
                rt = both_match.group(1)
                if rt not in current_vrf.import_targets:
                    current_vrf.import_targets.append(rt)
                if rt not in current_vrf.export_targets:
                    current_vrf.export_targets.append(rt)

    return list(vrfs.values())


def parse_iosxr_vrf(output: str) -> List[VRFInfo]:
    """Parse IOS-XR 'show vrf detail' output."""
    vrfs: Dict[str, VRFInfo] = {}
    current_vrf = None

    for line in output.split('\n'):
        line = line.strip()

        # VRF name line: "VRF <name>; RD <rd>;"
        vrf_match = re.match(r'VRF\s+(\S+).*?RD\s+(\S+)', line, re.IGNORECASE)
        if vrf_match:
            vrf_name_raw = vrf_match.group(1)
            vrf_name = normalize_vrf_name(vrf_name_raw)
            rd_raw = vrf_match.group(2)
            if vrf_name != 'default':
                current_vrf = VRFInfo(name=vrf_name, rd=rd_raw)
                vrfs[vrf_name] = current_vrf
            continue

        # Route target lines (IOS-XR format)
        if current_vrf:
            # Import: "import route-target 65000:100" or "  Import RT: 65000:100"
            import_match = re.search(r'(?:import\s+route-target|Import\s+RT:?)\s+(\d+:\d+)', line, re.IGNORECASE)
            if import_match:
                rt = import_match.group(1)
                if rt not in current_vrf.import_targets:
                    current_vrf.import_targets.append(rt)

            # Export: "export route-target 65000:100" or "  Export RT: 65000:100"
            export_match = re.search(r'(?:export\s+route-target|Export\s+RT:?)\s+(\d+:\d+)', line, re.IGNORECASE)
            if export_match:
                rt = export_match.group(1)
                if rt not in current_vrf.export_targets:
                    current_vrf.export_targets.append(rt)

    return list(vrfs.values())


def parse_nxos_vrf(output: str) -> List[VRFInfo]:
    """Parse NX-OS 'show vrf detail' output."""
    vrfs: Dict[str, VRFInfo] = {}
    current_vrf = None

    for line in output.split('\n'):
        line = line.strip()

        # VRF name line: "VRF-Name: <name>, VRF-ID: <id>, State: Up"
        vrf_match = re.match(r'VRF[_-]Name:\s+(\S+)', line, re.IGNORECASE)
        if vrf_match:
            vrf_name_raw = vrf_match.group(1)
            vrf_name = normalize_vrf_name(vrf_name_raw)
            if vrf_name not in ['default', 'management']:
                current_vrf = VRFInfo(name=vrf_name)
                vrfs[vrf_name] = current_vrf
            continue

        # RD line: "RD: 65000:100"
        if current_vrf:
            rd_match = re.match(r'RD:\s+(\S+)', line, re.IGNORECASE)
            if rd_match:
                rd_raw = rd_match.group(1)
                current_vrf.rd = normalize_rd(rd_raw)

            # Route target lines
            # Import: "route-target import 65000:100"
            import_match = re.search(r'route-target\s+import\s+(\d+:\d+)', line, re.IGNORECASE)
            if import_match:
                rt = import_match.group(1)
                if rt not in current_vrf.import_targets:
                    current_vrf.import_targets.append(rt)

            # Export: "route-target export 65000:100"
            export_match = re.search(r'route-target\s+export\s+(\d+:\d+)', line, re.IGNORECASE)
            if export_match:
                rt = export_match.group(1)
                if rt not in current_vrf.export_targets:
                    current_vrf.export_targets.append(rt)

    return list(vrfs.values())


# ============================================================================
# VRF Collection
# ============================================================================

async def collect_vrf_info(device: Dict[str, str], username: str, password: str) -> DeviceVRFResult:
    """
    Collect VRF information from a single device.

    Args:
        device: Device dictionary with 'name', 'host', 'platform'
        username: SSH username
        password: SSH password

    Returns:
        DeviceVRFResult object
    """
    device_name = device.get('name', device.get('host', 'unknown'))
    platform = device.get('platform', 'cisco_iosxe')
    host = device.get('host', device_name)

    result = DeviceVRFResult(device_name=device_name, platform=platform)

    try:
        console_logger.info(f"Connecting to {device_name} ({host})...")

        async with connect_device(host, platform, username, password) as conn:
            # Get VRF command for platform
            command = VRF_COMMANDS.get(platform, "show ip vrf detail")
            console_logger.info(f"  Running: {command}")

            # Send command
            response = await conn.send_command(command)

            # Try TextFSM parsing first
            try:
                parsed_output = response.textfsm_parse_output()

                if parsed_output:
                    console_logger.debug(f"  TextFSM parsing succeeded for {device_name}")
                    result.vrfs = parse_vrf_textfsm(parsed_output, platform)
                else:
                    # Fallback to raw parsing
                    console_logger.debug(f"  TextFSM parsing returned empty, using raw parsing for {device_name}")
                    result.vrfs = parse_vrf_textfsm(response.result, platform)
            except Exception as parse_error:
                console_logger.debug(f"  TextFSM parsing failed, using raw parsing: {parse_error}")
                result.vrfs = parse_vrf_textfsm(response.result, platform)

            console_logger.info(f"  ✓ Collected {len(result.vrfs)} VRFs from {device_name}")

            # Log VRF details
            for vrf in result.vrfs:
                console_logger.debug(f"    - {vrf.name} (RD: {vrf.rd or 'N/A'})")
                if vrf.import_targets:
                    console_logger.debug(f"      Import: {', '.join(vrf.import_targets)}")
                if vrf.export_targets:
                    console_logger.debug(f"      Export: {', '.join(vrf.export_targets)}")

    except Exception as e:
        result.success = False
        result.error = str(e)
        error_msg = f"Failed to collect VRF info from {device_name}: {e}"
        console_logger.error(f"  ✗ {error_msg}")
        error_logger.error(error_msg, exc_info=True)

    return result


async def collect_all_devices(devices: List[Dict[str, str]], username: str, password: str) -> List[DeviceVRFResult]:
    """
    Collect VRF information from all devices concurrently.

    Args:
        devices: List of device dictionaries
        username: SSH username
        password: SSH password

    Returns:
        List of DeviceVRFResult objects
    """
    tasks = [collect_vrf_info(device, username, password) for device in devices]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    # Convert exceptions to failed results
    final_results = []
    for i, result in enumerate(results):
        if isinstance(result, Exception):
            device_name = devices[i].get('name', devices[i].get('host', 'unknown'))
            platform = devices[i].get('platform', 'unknown')
            failed_result = DeviceVRFResult(device_name=device_name, platform=platform)
            failed_result.success = False
            failed_result.error = str(result)
            error_logger.error(f"Exception collecting from {device_name}: {result}", exc_info=result)
            final_results.append(failed_result)
        else:
            final_results.append(result)

    return final_results


# ============================================================================
# NetBox Integration
# ============================================================================

class NetBoxClient:
    """NetBox API client for VRF and route-target management."""

    def __init__(self, url: str, token: str, verify_ssl: bool = True):
        self.url = url.rstrip('/')
        self.token = token
        self.headers = {
            "Authorization": f"Token {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        self.verify_ssl = verify_ssl
        self.client: Optional[httpx.AsyncClient] = None

    async def __aenter__(self):
        self.client = httpx.AsyncClient(
            headers=self.headers,
            verify=self.verify_ssl,
            timeout=30.0
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.client:
            await self.client.aclose()

    async def create_or_update_route_target(self, rt: str) -> Optional[int]:
        """
        Create or get existing route target in NetBox.

        Args:
            rt: Route target in format ASN:NN (e.g., "65000:100")

        Returns:
            Route target ID or None on failure
        """
        try:
            # Check if route target exists
            response = await self.client.get(
                f"{self.url}/api/ipam/route-targets/",
                params={"name": rt}
            )

            if response.status_code == 200:
                results = response.json().get('results', [])
                if results:
                    rt_id = results[0]['id']
                    console_logger.debug(f"    Route target {rt} already exists (ID: {rt_id})")
                    return rt_id

            # Create new route target
            response = await self.client.post(
                f"{self.url}/api/ipam/route-targets/",
                json={"name": rt}
            )

            if response.status_code == 201:
                rt_id = response.json()['id']
                console_logger.info(f"    Created route target: {rt} (ID: {rt_id})")
                return rt_id
            elif response.status_code == 400:
                # May already exist due to race condition
                error_data = response.json()
                console_logger.debug(f"    Route target {rt} creation conflict: {error_data}")
                # Try to get it again
                response = await self.client.get(
                    f"{self.url}/api/ipam/route-targets/",
                    params={"name": rt}
                )
                if response.status_code == 200:
                    results = response.json().get('results', [])
                    if results:
                        return results[0]['id']
            else:
                console_logger.error(f"    Failed to create route target {rt}: {response.status_code} - {response.text}")
                error_logger.error(f"Failed to create route target {rt}: {response.status_code} - {response.text}")

        except Exception as e:
            console_logger.error(f"    Exception creating route target {rt}: {e}")
            error_logger.error(f"Exception creating route target {rt}: {e}", exc_info=True)

        return None

    async def create_or_update_vrf(self, vrf: VRFInfo, device_name: str) -> bool:
        """
        Create or update VRF in NetBox with route targets.

        Args:
            vrf: VRFInfo object
            device_name: Name of device for logging

        Returns:
            True if successful, False otherwise
        """
        try:
            console_logger.info(f"  Processing VRF: {vrf.name}")

            # Get or create route targets
            import_rt_ids = []
            export_rt_ids = []

            # Process import route targets
            for rt in vrf.import_targets:
                rt_id = await self.create_or_update_route_target(rt)
                if rt_id:
                    import_rt_ids.append(rt_id)

            # Process export route targets
            for rt in vrf.export_targets:
                rt_id = await self.create_or_update_route_target(rt)
                if rt_id:
                    export_rt_ids.append(rt_id)

            # Check if VRF exists
            response = await self.client.get(
                f"{self.url}/api/ipam/vrfs/",
                params={"name": vrf.name}
            )

            vrf_data = {
                "name": vrf.name,
                "rd": vrf.rd,
                "description": f"Auto-discovered from {device_name}",
                "import_targets": import_rt_ids,
                "export_targets": export_rt_ids,
            }

            if response.status_code == 200:
                results = response.json().get('results', [])
                if results:
                    # Update existing VRF
                    vrf_id = results[0]['id']
                    response = await self.client.patch(
                        f"{self.url}/api/ipam/vrfs/{vrf_id}/",
                        json=vrf_data
                    )

                    if response.status_code == 200:
                        console_logger.info(f"    ✓ Updated VRF: {vrf.name}")
                        return True
                    else:
                        console_logger.error(f"    ✗ Failed to update VRF {vrf.name}: {response.status_code} - {response.text}")
                        error_logger.error(f"Failed to update VRF {vrf.name} from {device_name}: {response.status_code} - {response.text}")
                        return False

            # Create new VRF
            response = await self.client.post(
                f"{self.url}/api/ipam/vrfs/",
                json=vrf_data
            )

            if response.status_code == 201:
                console_logger.info(f"    ✓ Created VRF: {vrf.name}")
                return True
            else:
                console_logger.error(f"    ✗ Failed to create VRF {vrf.name}: {response.status_code} - {response.text}")
                error_logger.error(f"Failed to create VRF {vrf.name} from {device_name}: {response.status_code} - {response.text}")
                return False

        except Exception as e:
            console_logger.error(f"    ✗ Exception processing VRF {vrf.name}: {e}")
            error_logger.error(f"Exception processing VRF {vrf.name} from {device_name}: {e}", exc_info=True)
            return False


async def push_to_netbox(results: List[DeviceVRFResult], netbox_url: str, netbox_token: str, verify_ssl: bool = True):
    """
    Push VRF data to NetBox.

    Args:
        results: List of DeviceVRFResult objects
        netbox_url: NetBox URL
        netbox_token: NetBox API token
        verify_ssl: Verify SSL certificates
    """
    console_logger.info(f"\n{'='*60}")
    console_logger.info("Pushing VRF data to NetBox...")
    console_logger.info(f"{'='*60}")

    async with NetBoxClient(netbox_url, netbox_token, verify_ssl) as client:
        for result in results:
            if not result.success:
                console_logger.warning(f"Skipping {result.device_name} (collection failed)")
                continue

            console_logger.info(f"\n{result.device_name}:")
            for vrf in result.vrfs:
                await client.create_or_update_vrf(vrf, result.device_name)


# ============================================================================
# JSON Export
# ============================================================================

def export_to_json(results: List[DeviceVRFResult], output_file: str):
    """
    Export VRF data to JSON file.

    Args:
        results: List of DeviceVRFResult objects
        output_file: Output file path
    """
    console_logger.info(f"\n{'='*60}")
    console_logger.info(f"Exporting VRF data to JSON: {output_file}")
    console_logger.info(f"{'='*60}")

    data = {
        "collection_timestamp": datetime.now().isoformat(),
        "total_devices": len(results),
        "successful_devices": sum(1 for r in results if r.success),
        "failed_devices": sum(1 for r in results if not r.success),
        "devices": [result.to_dict() for result in results],
    }

    try:
        output_path = Path(output_file)
        output_path.parent.mkdir(parents=True, exist_ok=True)

        with open(output_path, 'w') as f:
            json.dump(data, f, indent=2, default=str)

        console_logger.info(f"✓ Successfully exported VRF data to {output_file}")
    except Exception as e:
        console_logger.error(f"✗ Failed to export JSON: {e}")
        error_logger.error(f"Failed to export JSON to {output_file}: {e}", exc_info=True)


# ============================================================================
# Configuration & Device Loading
# ============================================================================

def load_settings(config_file: Optional[str] = None) -> Dict[str, Any]:
    """
    Load settings from YAML file.

    Args:
        config_file: Path to config file (default: settings.yaml)

    Returns:
        Settings dictionary
    """
    config_paths = []

    if config_file:
        config_paths.append(config_file)

    config_paths.extend([
        "settings.yaml",
        os.path.expanduser("~/.dbcli/settings.yaml"),
        "../dbcli/settings.yaml",
    ])

    for path in config_paths:
        if os.path.exists(path):
            try:
                with open(path, 'r') as f:
                    settings = yaml.safe_load(f) or {}
                console_logger.debug(f"Loaded settings from {path}")
                return settings
            except Exception as e:
                console_logger.warning(f"Failed to load settings from {path}: {e}")

    return {}


def load_devices_from_file(file_path: str) -> List[Dict[str, str]]:
    """
    Load devices from YAML or JSON file.

    Expected format:
    devices:
      - name: router1
        host: 10.0.0.1
        platform: cisco_iosxe
      - name: router2
        host: 10.0.0.2
        platform: cisco_iosxr

    Args:
        file_path: Path to devices file

    Returns:
        List of device dictionaries
    """
    try:
        with open(file_path, 'r') as f:
            if file_path.endswith('.json'):
                data = json.load(f)
            else:
                data = yaml.safe_load(f)

        devices = data.get('devices', [])
        if not devices:
            console_logger.error(f"No devices found in {file_path}")
            sys.exit(1)

        console_logger.info(f"Loaded {len(devices)} devices from {file_path}")
        return devices

    except Exception as e:
        console_logger.error(f"Failed to load devices from {file_path}: {e}")
        sys.exit(1)


def get_credentials(username: Optional[str] = None, password: Optional[str] = None,
                   settings: Optional[Dict] = None) -> Tuple[str, str]:
    """
    Get credentials from arguments, environment, settings, or prompt.

    Args:
        username: Username from CLI argument
        password: Password from CLI argument
        settings: Settings dictionary

    Returns:
        Tuple of (username, password)
    """
    # Try CLI arguments first
    if not username:
        # Try environment variables
        username = os.getenv('NETWORK_USERNAME')

    if not username and settings:
        # Try settings file
        network_config = settings.get('network', {})
        environments = network_config.get('environments', [])
        if environments:
            env = environments[0]  # Use first environment
            username = env.get('username')

    if not username:
        # Prompt user
        username = input("Username: ").strip()

    if not password:
        # Try environment variable
        password = os.getenv('NETWORK_PASSWORD')

    if not password and settings:
        # Try settings file
        network_config = settings.get('network', {})
        environments = network_config.get('environments', [])
        if environments:
            env = environments[0]
            password = env.get('password')

    if not password:
        # Prompt user
        password = getpass.getpass("Password: ")

    return username, password


def get_netbox_config(netbox_url: Optional[str] = None, netbox_token: Optional[str] = None,
                     settings: Optional[Dict] = None) -> Tuple[Optional[str], Optional[str]]:
    """
    Get NetBox configuration from arguments, environment, or settings.

    Args:
        netbox_url: NetBox URL from CLI argument
        netbox_token: NetBox token from CLI argument
        settings: Settings dictionary

    Returns:
        Tuple of (netbox_url, netbox_token)
    """
    if not netbox_url:
        netbox_url = os.getenv('NETBOX_URL')

    if not netbox_url and settings:
        network_config = settings.get('network', {})
        environments = network_config.get('environments', [])
        if environments:
            env = environments[0]
            netbox_url = env.get('netbox_url')

    if not netbox_token:
        netbox_token = os.getenv('NETBOX_TOKEN')

    if not netbox_token and settings:
        network_config = settings.get('network', {})
        environments = network_config.get('environments', [])
        if environments:
            env = environments[0]
            netbox_token = env.get('netbox_token')

    return netbox_url, netbox_token


# ============================================================================
# CLI Interface
# ============================================================================

@click.command()
@click.option('--devices', '-d', type=click.Path(exists=True), required=True,
              help='YAML/JSON file containing device list')
@click.option('--output-json', '-o', type=click.Path(),
              help='Export VRF data to JSON file')
@click.option('--push-netbox', is_flag=True,
              help='Push VRF data to NetBox')
@click.option('--netbox-url', envvar='NETBOX_URL',
              help='NetBox URL (default: NETBOX_URL env var)')
@click.option('--netbox-token', envvar='NETBOX_TOKEN',
              help='NetBox API token (default: NETBOX_TOKEN env var)')
@click.option('--username', '-u', envvar='NETWORK_USERNAME',
              help='SSH username (default: NETWORK_USERNAME env var)')
@click.option('--password', '-p', envvar='NETWORK_PASSWORD',
              help='SSH password (default: NETWORK_PASSWORD env var)')
@click.option('--config', '-c', type=click.Path(exists=True),
              help='Settings YAML file')
@click.option('--error-log', default='vrf_errors.log',
              help='Error log file (default: vrf_errors.log)')
@click.option('--no-verify-ssl', is_flag=True,
              help='Disable SSL certificate verification')
@click.option('--verbose', '-v', is_flag=True,
              help='Enable verbose debug logging')
def main(devices, output_json, push_netbox, netbox_url, netbox_token,
         username, password, config, error_log, no_verify_ssl, verbose):
    """
    Gather VRF information from multi-vendor routers.

    Collects VRF names, route distinguishers, and route targets from
    Cisco IOS, IOS-XE, IOS-XR, and NX-OS devices using async scrapli.

    Supports exporting to JSON or pushing to NetBox for automatic
    VRF and route-target creation/updates.

    \b
    Example:
        # Export to JSON
        python gather_vrf_info.py -d devices.yaml -o vrfs.json

        # Push to NetBox
        python gather_vrf_info.py -d devices.yaml --push-netbox

        # Both
        python gather_vrf_info.py -d devices.yaml -o vrfs.json --push-netbox
    """
    # Setup logging
    if verbose:
        console_logger.setLevel(logging.DEBUG)

    setup_error_logging(error_log)

    # Load settings
    settings = load_settings(config)

    # Validate output options
    if not output_json and not push_netbox:
        console_logger.error("Error: Must specify either --output-json or --push-netbox (or both)")
        sys.exit(1)

    # Validate NetBox options
    if push_netbox:
        netbox_url, netbox_token = get_netbox_config(netbox_url, netbox_token, settings)
        if not netbox_url or not netbox_token:
            console_logger.error("Error: NetBox URL and token required for --push-netbox")
            console_logger.error("Set via --netbox-url/--netbox-token or NETBOX_URL/NETBOX_TOKEN env vars")
            sys.exit(1)

    # Load devices
    device_list = load_devices_from_file(devices)

    # Get credentials
    username, password = get_credentials(username, password, settings)

    # Print summary
    console_logger.info(f"\n{'='*60}")
    console_logger.info("VRF Information Gathering")
    console_logger.info(f"{'='*60}")
    console_logger.info(f"Devices: {len(device_list)}")
    console_logger.info(f"Username: {username}")
    console_logger.info(f"Output JSON: {output_json or 'None'}")
    console_logger.info(f"Push to NetBox: {'Yes' if push_netbox else 'No'}")
    if push_netbox:
        console_logger.info(f"NetBox URL: {netbox_url}")
    console_logger.info(f"Error log: {error_log}")
    console_logger.info(f"{'='*60}\n")

    # Collect VRF info from all devices
    results = asyncio.run(collect_all_devices(device_list, username, password))

    # Export to JSON if requested
    if output_json:
        export_to_json(results, output_json)

    # Push to NetBox if requested
    if push_netbox:
        asyncio.run(push_to_netbox(results, netbox_url, netbox_token, verify_ssl=not no_verify_ssl))

    # Print summary
    successful = sum(1 for r in results if r.success)
    failed = sum(1 for r in results if not r.success)
    total_vrfs = sum(len(r.vrfs) for r in results if r.success)

    console_logger.info(f"\n{'='*60}")
    console_logger.info("Collection Summary")
    console_logger.info(f"{'='*60}")
    console_logger.info(f"Total devices: {len(results)}")
    console_logger.info(f"Successful: {successful}")
    console_logger.info(f"Failed: {failed}")
    console_logger.info(f"Total VRFs collected: {total_vrfs}")

    if failed > 0:
        console_logger.warning(f"\n⚠ {failed} device(s) failed. Check {error_log} for details.")

    console_logger.info(f"{'='*60}\n")


if __name__ == '__main__':
    main()

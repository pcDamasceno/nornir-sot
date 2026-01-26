# NetBox IP Address Association Script

This script automatically associates unassigned IP addresses in NetBox with their corresponding device interfaces based on the description field.

## Features

- Finds all unassigned IP addresses in NetBox
- Parses descriptions in format "hostname - interface"
- Automatically associates IPs with matching device interfaces
- Supports dry-run mode to preview changes
- Provides detailed logging and summary statistics
- Can filter by VRF

## Installation

```bash
pip install -r requirements.txt
```

Or install dependencies individually:
```bash
pip install pynetbox python-dotenv
```

## Usage

### Using environment variables (recommended):

```bash
export NETBOX_URL="https://netbox.example.com"
export NETBOX_TOKEN="your-api-token-here"
python3 associate_unassigned_ips.py
```

### Using command-line arguments:

```bash
python3 associate_unassigned_ips.py --url https://netbox.example.com --token YOUR_TOKEN
```

### Dry run (preview changes without making them):

```bash
python3 associate_unassigned_ips.py --dry-run
```

### Process only specific VRF:

```bash
python3 associate_unassigned_ips.py --vrf-id 5
```

### Debug mode:

```bash
python3 associate_unassigned_ips.py --debug
```

### Disable SSL verification (not recommended for production):

```bash
python3 associate_unassigned_ips.py --no-verify-ssl
```

## Description Format

The script expects IP address descriptions in one of these formats:

- `hostname - interface` (e.g., "router1 - eth0")
- `hostname-interface` (e.g., "router1-eth0")
- `hostname_interface` (e.g., "router1_eth0")

## Example Output

```
2026-01-26 10:30:00 - INFO - Connected to NetBox at https://netbox.example.com
2026-01-26 10:30:01 - INFO - Fetching unassigned IP addresses...
2026-01-26 10:30:02 - INFO - Found 15 unassigned IP addresses

Processing: 10.0.1.1/24 - Description: 'router1 - GigabitEthernet0/0'
  Parsed: Device='router1', Interface='GigabitEthernet0/0'
  Found device: router1 (ID: 42)
  Found interface: GigabitEthernet0/0
✓ Associated 10.0.1.1/24 with router1:GigabitEthernet0/0

============================================================
IP ADDRESS ASSOCIATION SUMMARY
============================================================
Total unassigned IPs:    15
Processed:               12
Successfully associated: 10
Failed:                  0
Skipped:                 3
============================================================
```

## Integration with Ansible

This script complements the Ansible playbook in `roles/autonetops_discovery_to_netbox/tasks/create_ip_addresses.yml`. Run it after the Ansible playbook to clean up any unassigned IPs.

## Troubleshooting

### "Device not found"
- Check that the hostname in the description exactly matches the device name in NetBox
- The script attempts case-insensitive matching

### "Interface not found"
- Verify the interface name matches exactly (including case and special characters)
- Ensure the interface exists on the device in NetBox

### SSL Certificate Errors
- Use `--no-verify-ssl` flag (not recommended for production)
- Or install proper SSL certificates

## Environment Variables

Create a `.env` file in the same directory:

```
NETBOX_URL=https://netbox.example.com
NETBOX_TOKEN=your-token-here
```

The script will automatically load these variables if `python-dotenv` is installed.

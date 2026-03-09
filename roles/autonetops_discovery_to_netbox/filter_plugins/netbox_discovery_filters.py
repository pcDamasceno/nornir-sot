"""
NetBox Discovery Role - Filter Plugins
Provides custom filters for data processing and normalization
"""

import re

CANONICAL_INTERFACE_MAP = {
    # abbreviation: canonical name (case-sensitive output)
    'mgmt': 'Management',
    'mgt': 'Management',
    'eth': 'Ethernet',
    'et': 'Ethernet',
    'fa': 'FastEthernet',
    'ge': 'GigabitEthernet',
    'gi': 'GigabitEthernet',
    'te': 'TenGigabitEthernet',
    'xe': 'TenGigabitEthernet',
    'tw': 'TwentyFiveGigE',
    'fo': 'FortyGigabitEthernet',
    'hu': 'HundredGigabitEthernet',
    'po': 'Port-channel',
    'port-channel': 'Port-channel',   # already correct forms
    'portchannel': 'Port-channel',
    'pc': 'Port-channel',
    'lo': 'Loopback',
    'vl': 'Vlan',
    'vlan': 'Vlan',
    'tun': 'Tunnel',
    'tu': 'Tunnel',
    'br': 'Bridge',
}

class FilterModule(object):
    """Custom filters for NetBox discovery role"""

    def filters(self):
        return {
            'normalize_interface_name': self.normalize_interface_name,
            'determine_device_type': self.determine_device_type,
            'extract_interface_type': self.extract_interface_type,
            'is_virtual_interface': self.is_virtual_interface,
            'is_management_interface': self.is_management_interface,
            'should_include_interface': self.should_include_interface,
            'normalize_mac_address': self.normalize_mac_address,
            'enhance_lldp_with_details': self.enhance_lldp_with_details,
            'extract_os_version': self.extract_os_version
        }

    def normalize_interface_name(self, interface_name: str) -> str:

        if not interface_name:
            return interface_name

        original = interface_name.strip()

        # Build regex: match any known abbreviation at the beginning or after space/non-letter
        patterns = []
        for abbr in CANONICAL_INTERFACE_MAP:
            # Match: start of string OR non-letter before, then abbr (case-insensitive), then non-letter or end
            pattern = rf'(^|[^a-zA-Z]){re.escape(abbr)}([^a-zA-Z]|$)'
            patterns.append((pattern, CANONICAL_INTERFACE_MAP[abbr]))

        # Sort by length of abbreviation descending
        patterns.sort(key=lambda x: len(x[0]), reverse=True)

        result = original
        for pattern, replacement in patterns:
            def repl(match):
                # Preserve separator before and after
                before = match.group(1)
                after = match.group(2)
                return before + replacement + after

            new_result = re.sub(pattern, repl, result, count=1, flags=re.IGNORECASE)
            if new_result != result:
                result = new_result
                break  # only one replacement per interface name

        return result.capitalize()

    def determine_device_type(self, model, network_os, device_type_mapping):
        """
        Determine NetBox device type based on model and network OS
        Example device_type_mapping structure:
        cisco, ios, mapping
        """
        #if not model or not network_os:
        #    return "unknown"

        vendor_mapping = device_type_mapping.get(network_os.lower(), {})
        default_type = vendor_mapping.get('default', 'unknown')

        # Check patterns for specific device types
        patterns = vendor_mapping.get('patterns', [])
        for pattern_config in patterns:
            if re.search(pattern_config['regex'], model, re.IGNORECASE):
                return pattern_config['type']

        return default_type

    def extract_interface_type(self, interface_name):
        """
        Extract NetBox interface type from interface name
        """
        if not interface_name:
            return 'other'

        interface_lower = interface_name.lower()

        # Check each mapping pattern
        #for pattern, interface_type in interface_type_mapping.items():
        #    if pattern.lower() in interface_lower:
        #        return interface_type

        # Default mappings based on common patterns
        if any(pattern in interface_lower for pattern in ['.']):
            return 'virtual'
        elif any(pattern in interface_lower for pattern in ['gigabit', 'gi']):
            return '1000base-t'
        elif any(pattern in interface_lower for pattern in ['tengigabit', 'te']):
            return '10gbase-t'
        elif any(pattern in interface_lower for pattern in ['fast', 'fa']):
            return '100base-tx'
        elif any(pattern in interface_lower for pattern in ['ethernet', 'eth']):
            return '1000base-t'
        elif any(pattern in interface_lower for pattern in ['loopback', 'lo']):
            return 'virtual'
        elif any(pattern in interface_lower for pattern in ['vlan', 'vl']):
            return 'virtual'
        elif any(pattern in interface_lower for pattern in ['tunnel', 'tu']):
            return 'virtual'
        elif any(pattern in interface_lower for pattern in ['management', 'mgmt']):
            return '1000base-t'

        return 'other'

    def is_virtual_interface(self, interface_name):
        """
        Determine if an interface is virtual based on its name
        """
        if not interface_name:
            return False

        if '.' in interface_name:
            return True

        virtual_patterns = [
            r'^loopback',
            r'^vlan',
            r'^tunnel',
            r'^nve',
            r'^vxlan',
            r'^bridge',
            r'^null'
        ]

        interface_lower = interface_name.lower()
        return any(re.match(pattern, interface_lower) for pattern in virtual_patterns)

    def is_management_interface(self, interface_name):
        """
        Determine if an interface is a management interface based on its name
        """
        if not interface_name:
            return False

        management_patterns = [
            r'^Management',
            r'^management',
            r'^mgmt',
            r'^mgt',
            r'^ma\d+',  # ma0, ma1, (Juniper)
            r'^fxp\d+',  # fxp0 (Juniper management)
            r'^em\d+',  # em0 (Juniper management)
        ]

        interface_lower = interface_name.lower()
        return any(re.match(pattern, interface_lower) for pattern in management_patterns)

    def should_include_interface(self, interface_name, interface_filters):
        """
        Determine if an interface should be included based on filters
        """
        if not interface_name:
            return False

        # Check exclude patterns
        exclude_patterns = interface_filters.get('exclude_patterns', [])
        for pattern in exclude_patterns:
            if re.match(pattern, interface_name, re.IGNORECASE):
                return False

        # Check include patterns (if specified)
        include_patterns = interface_filters.get('include_patterns', [])
        if include_patterns:
            included = False
            for pattern in include_patterns:
                if re.match(pattern, interface_name, re.IGNORECASE):
                    included = True
                    break
            if not included:
                return False

        return True

    def normalize_mac_address(self, mac_address):
        """
        Normalize MAC address format for NetBox
        """
        if not mac_address or mac_address == '':
            return None

        # Remove common separators and convert to lowercase
        mac_clean = re.sub(r'[:\-\.]', '', mac_address.lower())

        # Validate MAC address format
        if not re.match(r'^[0-9a-f]{12}$', mac_clean):
            return None

        # Format as XX:XX:XX:XX:XX:XX
        formatted_mac = ':'.join([mac_clean[i:i+2] for i in range(0, 12, 2)])

        return formatted_mac

    def enhance_lldp_with_details(self, lldp_neighbors, lldp_details):
        """
        Enhance LLDP neighbor data with detailed information
        """
        if not lldp_neighbors or not lldp_details:
            return lldp_neighbors

        enhanced_neighbors = []

        for neighbor in lldp_neighbors:
            enhanced_neighbor = neighbor.copy()

            # Try to find matching detailed information
            local_interface = neighbor.get('local_interface', '')

            if local_interface in lldp_details:
                detail_info = lldp_details[local_interface]

                # Add detailed information if available
                if isinstance(detail_info, list) and len(detail_info) > 0:
                    detail = detail_info[0]  # Take first neighbor if multiple

                    enhanced_neighbor.update({
                        'remote_system_description': detail.get('remote_system_description', ''),
                        'remote_chassis_id': detail.get('remote_chassis_id', ''),
                        'remote_port_id': detail.get('remote_port_id', ''),
                        'remote_port_description': detail.get('remote_port_description', ''),
                        'remote_system_capabilities': detail.get('remote_system_capabilities', [])
                    })

            enhanced_neighbors.append(enhanced_neighbor)

        return enhanced_neighbors

    def extract_os_version(self, os_version_string):
        """
        Extract version number from complex OS version strings
        Examples:
        - 'Linux Software (X86_64BI_LINUX-ADVENTERPRISEK9-M), Version 17.12.1, RELEASE SOFTWARE (fc5)' -> '17.12.1'
        - '15.2(4)S5 [IOS xe]' -> '15.2(4)S5'
        - 'v2.1.0 [build 123]' -> '2.1.0'
        """
        if not os_version_string:
            return 'Unknown'

        os_version_string = str(os_version_string).strip()

        # Remove common quote characters and trailing markers
        os_version_string = os_version_string.strip("\"',;)=> ")

        # Try to match version patterns in order of specificity
        # Pattern 1: Match "Version X.X.X" explicitly
        version_match = re.search(r'[V|v]ersion\s+(\d+[\.\d]+)', os_version_string)
        if version_match:
            return version_match.group(1)

        # Pattern 2: Match semantic versioning (X.Y.Z or X.Y.Z(W)S# etc.) at start or after keywords
        version_match = re.search(r'(\d+\.\d+(?:\.\d+)?(?:\([^)]*\))?(?:[A-Z]\d+)*)', os_version_string)
        if version_match:
            return version_match.group(1)

        # Pattern 3: Match just version numbers with dots
        version_match = re.search(r'(\d+[\.\d]+)', os_version_string)
        if version_match:
            return version_match.group(1)

        # Fallback: return the first 50 characters or the whole string
        return os_version_string[:50] if len(os_version_string) > 50 else os_version_string


"""
The discovery contract.

Three layers, each a Pydantic model, each the boundary between a part somebody
else may replace and a part this project owns:

    CollectedFacts    what a collector plugin returns  (schemas/facts.py)
    DiscoveryResult   what a sink plugin receives      (schemas/discovery.py)
    SyncReport        what a sink plugin returns       (schemas/sync.py)

Import them from here rather than from the submodules -- this is the surface
that is versioned (SCHEMA_VERSION) and kept stable for plugins.

    from nornir_sot.schemas import CollectedFacts, DiscoveryResult

See docs/plugins.md for how to write a plugin against them.
"""

from nornir_sot.schemas.base import SCHEMA_VERSION, DiscoverySchema
from nornir_sot.schemas.discovery import (
    DiscoveredDevice,
    DiscoveredFirewallRule,
    DiscoveredInterface,
    DiscoveredIP,
    DiscoveredLLDPNeighbor,
    DiscoveredVRF,
    DiscoveredZone,
    DiscoveryResult,
)
from nornir_sot.schemas.facts import (
    CollectedFacts,
    DeviceFacts,
    FirewallPolicyFacts,
    InterfaceAddressFacts,
    InterfaceFacts,
    IPAddressFacts,
    LLDPNeighborDetailFacts,
    LLDPNeighborFacts,
    NetworkInstanceFacts,
    NetworkInstanceInterfaces,
    NetworkInstanceState,
    RouteTargets,
)
from nornir_sot.schemas.sync import SyncReport

__all__ = [
    "SCHEMA_VERSION",
    "DiscoverySchema",
    # Collector contract
    "CollectedFacts",
    "DeviceFacts",
    "InterfaceFacts",
    "InterfaceAddressFacts",
    "IPAddressFacts",
    "LLDPNeighborFacts",
    "LLDPNeighborDetailFacts",
    "NetworkInstanceFacts",
    "NetworkInstanceInterfaces",
    "NetworkInstanceState",
    "RouteTargets",
    "FirewallPolicyFacts",
    # Sink contract
    "DiscoveryResult",
    "DiscoveredDevice",
    "DiscoveredInterface",
    "DiscoveredIP",
    "DiscoveredVRF",
    "DiscoveredLLDPNeighbor",
    "DiscoveredFirewallRule",
    "DiscoveredZone",
    "SyncReport",
]

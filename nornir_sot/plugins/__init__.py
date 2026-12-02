"""
The plugin system.

    from nornir_sot.plugins import Collector, CollectContext
    from nornir_sot.schemas import CollectedFacts

Subclass `Collector` to add a vendor, `Sink` to add a source of truth, then
advertise the class from your own package's entry points -- "nornir_sot.collectors"
or "nornir_sot.sinks". Nothing here needs to change for either.

See docs/plugins.md.
"""

from nornir_sot.plugins.base import (
    CollectContext,
    Collector,
    Sink,
    SyncContext,
)
from nornir_sot.plugins.registry import (
    COLLECTOR_ENTRY_POINT_GROUP,
    SINK_ENTRY_POINT_GROUP,
    PluginNotFound,
    PluginRegistry,
    collector_for_platform,
    collectors,
    describe_plugins,
    register_collector,
    register_sink,
    sinks,
)

__all__ = [
    "Collector",
    "CollectContext",
    "Sink",
    "SyncContext",
    "PluginRegistry",
    "PluginNotFound",
    "collectors",
    "sinks",
    "register_collector",
    "register_sink",
    "collector_for_platform",
    "describe_plugins",
    "COLLECTOR_ENTRY_POINT_GROUP",
    "SINK_ENTRY_POINT_GROUP",
]

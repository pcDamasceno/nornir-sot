"""
operations.py - Collection as Nornir Operations, one per part of CollectedFacts.

An Operation is a contract: a name, an input (`CollectParams`) and an output
(a `CollectedFacts` holding only the sections that operation gathered). An
implementation is a plain task registered for one (operation, platform,
connection):

    from nornir_sot.operations import CollectParams, Neighbors, implements
    from nornir_sot.schemas import CollectedFacts

    @implements(Neighbors, "netmiko", "routeros")
    def routeros_neighbors(task, params: CollectParams) -> CollectedFacts:
        ...
        return CollectedFacts(lldp_neighbors=neighbors)

`platform` is the host's `platform` as the inventory spells it ("ios",
"srlinux"), the same vocabulary `Collector.platforms` uses; "*" registers a
backend that is platform-agnostic by itself (NAPALM). A package can also declare
its tasks under Nornir's "nornir.plugins.operation_tasks" entry-point group,
named "<operation>.<platform>.<connection>".

`OperationCollector` runs the selected operations for one device and merges
what they return. What is selected comes from `operations:` in settings.yaml
(or on a group, or --operations); `facts` and `interfaces` always run, because
nothing can be synced without them.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar

from nornir.core.exceptions import NornirSubTaskError, OperationNotRegisteredError
from nornir.core.operations import Operation, OperationRegistry
from nornir.core.task import Result

from nornir_sot.plugins.base import CollectContext, Collector
from nornir_sot.schemas import CollectedFacts

logger = logging.getLogger("discovery.collect")


@dataclass(frozen=True)
class CollectParams:
    """Input of every collection operation: the run's settings."""

    settings: Mapping[str, Any] = field(default_factory=dict)


class Facts(Operation[CollectParams, CollectedFacts]):
    """`facts`: hostname, vendor, model, serial, OS version."""

    name = "facts"


class Interfaces(Operation[CollectParams, CollectedFacts]):
    """`interfaces`, plus `interfaces_ip` where the same command carries them."""

    name = "interfaces"


class InterfacesIP(Operation[CollectParams, CollectedFacts]):
    """`interfaces_ip`, and `complete` for the families read in full."""

    name = "interfaces_ip"


class Neighbors(Operation[CollectParams, CollectedFacts]):
    """`lldp_neighbors` and `lldp_neighbors_detail`: LLDP, with CDP merged in."""

    name = "neighbors"


class Vrfs(Operation[CollectParams, CollectedFacts]):
    """`network_instances` and the `vrf_*` sections."""

    name = "vrfs"


class Vlans(Operation[CollectParams, CollectedFacts]):
    """`vlans`: NAPALM get_vlans() shape, keyed by VLAN id."""

    name = "vlans"


class FirewallPolicies(Operation[CollectParams, CollectedFacts]):
    """`firewall_policies`: NAPALM get_firewall_policies() shape."""

    name = "firewall_policies"


# In the order they run: a later operation wins where two fill the same key.
OPERATIONS: tuple[type[Operation[CollectParams, CollectedFacts]], ...] = (
    Facts,
    Interfaces,
    InterfacesIP,
    Neighbors,
    Vrfs,
    Vlans,
    FirewallPolicies,
)
OPERATION_NAMES = tuple(operation.name for operation in OPERATIONS)
# Without these there is no device to write, so they run whatever was selected
# and their failure fails the device. Any other operation is best-effort.
REQUIRED = ("facts", "interfaces")
# Collected only when asked for by name: firewall_policies only reaches sinks that
# map it (Infrahub), and no sink writes vlans yet.
OPT_IN = ("vlans", "firewall_policies")


def implements(
    operation: type[Operation[Any, Any]], connection: str, *platforms: str
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register the decorated task as `operation` over `connection` for each platform."""

    def register(task: Callable[..., Any]) -> Callable[..., Any]:
        for platform in platforms:
            OperationRegistry.register(
                operation=operation.name, platform=platform, connection=connection, task=task
            )
        return task

    return register


def unwrap(exc: Exception) -> Exception:
    """
    NornirSubTaskError stringifies to just "Subtask: napalm_get (failed)".
    Dig out the driver exception it wraps, so failures are diagnosable.
    """
    if isinstance(exc, NornirSubTaskError):
        for result in exc.result:
            if result.exception:
                return result.exception
    return exc


def brief(exc: Exception) -> str:
    """
    One console-sized line for an exception. NAPALM's IOS-XR errors append the
    whole XML request after "Original call was:", which is noise on the console.
    """
    text = str(exc).split("Original call was:")[0].strip()
    first = text.splitlines()[0][:200] if text else ""
    return f"{type(exc).__name__}: {first}" if first else type(exc).__name__


def selected(ctx: CollectContext) -> list[type[Operation[CollectParams, CollectedFacts]]]:
    """The operations to run for this device, in order."""
    chosen = ctx.option("operations")
    if chosen is None:
        chosen = set(OPERATION_NAMES) - set(OPT_IN)
        if not ctx.option("sync_vrfs", True):
            chosen.discard("vrfs")
        # NetBox uses neighbours for cables only; other sinks may map them.
        if not ctx.option("create_cables", False) and ctx.option("sink", "netbox") == "netbox":
            chosen.discard("neighbors")
    return [op for op in OPERATIONS if op.name in REQUIRED or op.name in chosen]


def is_timeout(exc: BaseException) -> bool:
    """
    A read or connect timeout, from any transport (Netmiko, Paramiko, Scrapli,
    sockets), or anything raised from one: pyeapi re-raises its timeout as a
    ConnectionError that only says "timed out".
    """
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if (
            isinstance(exc, TimeoutError)
            or "timeout" in type(exc).__name__.lower()
            or "timed out" in str(exc).lower()
        ):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def merge(into: CollectedFacts, part: CollectedFacts) -> None:
    """Fold one operation's sections into the device's facts; the later one wins per key."""
    for name, value in part:
        current = getattr(into, name, None)
        if isinstance(current, dict) and isinstance(value, dict):
            current.update(value)
        elif isinstance(current, list):
            current.extend(v for v in value if v not in current)
        elif name == "facts":
            if value != type(value)():
                into.facts = value
        elif name != "schema_version":  # a vendor's own extra key
            setattr(into, name, value)


def _implementation(operation: str, platform: str, connection: str) -> Callable[..., Any]:
    missing: OperationNotRegisteredError | None = None
    for key in (platform, "*"):
        try:
            return OperationRegistry.get(operation, key, connection).task
        except OperationNotRegisteredError as e:
            missing = missing or e
    raise missing  # the one that names the host's own platform


class OperationCollector(Collector):
    """
    A collector whose work is the operations registered for its connection.

    A subclass only declares itself::

        class MikroTikCollector(OperationCollector):
            name = "mikrotik"
            platforms = ("routeros",)
            connection = "netmiko"
    """

    #: The connection its operations are registered under. Defaults to `name`.
    connection: ClassVar[str] = ""

    def steps(self, ctx: CollectContext) -> Generator[tuple[int, int, str], None, CollectedFacts]:
        connection = self.connection or self.name
        platform = ctx.platform.lower()
        params = CollectParams(ctx.settings)
        operations = selected(ctx)
        facts = CollectedFacts()

        for index, operation in enumerate(operations):
            yield index, len(operations), operation.name
            start = time.monotonic()
            try:
                # Called directly rather than through task.run(): a command an
                # operation tolerates failing would mark the whole subtask failed.
                part = _implementation(operation.name, platform, connection)(ctx.task, params)
                if isinstance(part, Result):
                    part = part.result
                if not isinstance(part, CollectedFacts):
                    raise TypeError(f"returned {type(part).__name__}, expected CollectedFacts")
                merge(facts, part)
            except Exception as e:
                cause = unwrap(e)
                prefix = f"{'timed out: ' if is_timeout(cause) else ''}{type(cause).__name__}: "
                reason = f"{prefix}{cause}"
                if operation.name in REQUIRED:
                    raise RuntimeError(f"operation '{operation.name}' failed: {reason}") from e
                # No implementation is the normal case for a platform that has
                # no such thing (Linux has no neighbours); a failure is not.
                level = (
                    logging.DEBUG if isinstance(e, OperationNotRegisteredError) else logging.WARNING
                )
                logger.log(level, f"[{ctx.name}] operation '{operation.name}' skipped: {reason}")
                if not isinstance(e, OperationNotRegisteredError):
                    # The log keeps the full text; Netmiko's runs to ten lines.
                    first = next((ln.strip() for ln in str(cause).splitlines() if ln.strip()), "")
                    facts.skipped_operations[operation.name] = f"{prefix}{first}"
            finally:
                logger.debug(
                    f"[{ctx.name}] operation '{operation.name}' took "
                    f"{time.monotonic() - start:.1f}s"
                )

        # Nothing downstream can create a device with no name; the inventory
        # name stands in as the last resort.
        facts.require_hostname(fallback=ctx.name)
        logger.info(f"[{ctx.name}] Collected over {connection}: {facts.summary()}")
        # Operations may build their sections from plain dicts.
        return facts.normalized()

    def collect(self, ctx: CollectContext) -> CollectedFacts:
        steps = self.steps(ctx)
        try:
            while True:
                next(steps)
        except StopIteration as done:
            return done.value

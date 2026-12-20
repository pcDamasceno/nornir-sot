"""Schema-driven Infrahub sink. All target-specific choices live in YAML."""
from __future__ import annotations

import ipaddress
import threading
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from nornir_sot.plugins import Sink, SyncContext
from nornir_sot.schemas import SyncReport


class Value(BaseModel):
    """A dotted source path or an explicit literal (including false and zero)."""
    model_config = ConfigDict(extra="forbid")
    source: str | None = None
    value: Any = None

    @model_validator(mode="after")
    def check_choice(self):
        if (self.source is not None) == ("value" in self.model_fields_set):
            raise ValueError("Specify exactly one of source or value")
        return self

    def resolve(self, scope: dict) -> Any:
        if self.source is None:
            return self.value
        current = scope
        for part in self.source.split("."):
            if not isinstance(current, dict) or part not in current:
                raise ValueError(f"Unknown source path: {self.source}")
            current = current[part]
        return current


class Relationship(BaseModel):
    """
    A peer looked up by filters. On a cardinality-many relationship one filter
    may resolve to a list: one peer is looked up per element, and the peers are
    added to the relationship (never removed).
    """
    model_config = ConfigDict(extra="forbid")
    kind: str
    filters: dict[str, Value] = Field(min_length=1)
    optional: bool = False


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    collection: Literal[
        "device", "interfaces", "ip_addresses", "vrfs", "lldp_neighbors", "zones", "firewall_rules"
    ]
    kind: str
    identity: dict[str, Value] = Field(min_length=1)
    attributes: dict[str, Value] = Field(default_factory=dict)
    relationships: dict[str, Relationship] = Field(default_factory=dict)
    when: dict[str, Any] = Field(default_factory=dict)
    update_existing: bool = True


class MappingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    rules: list[Rule] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_names(self):
        if len({r.name for r in self.rules}) != len(self.rules):
            raise ValueError("Mapping rule names must be unique")
        return self


def resolve_filters(spec: dict[str, Value], scope: dict) -> dict:
    values = {key: value.resolve(scope) for key, value in spec.items()}
    if any(value is None or value == "" for value in values.values()):
        raise ValueError("Identity/relationship filters cannot be empty")
    return values


def make_client(settings: dict):
    """An Infrahub SDK client from settings; shared by the sink and --from infrahub."""
    try:
        from infrahub_sdk import InfrahubClientSync
    except ImportError as exc:
        raise RuntimeError("Install the Infrahub extra: pip install '.[infrahub]'") from exc
    return InfrahubClientSync(
        address=settings.get("infrahub_address", ""),
        config={"api_token": settings["infrahub_token"]} if settings.get("infrahub_token") else {},
    )


class InfrahubSink(Sink):
    name = "infrahub"
    description = "Infrahub with configurable, schema-validated YAML mappings"

    def __init__(self, settings=None, client=None):
        super().__init__(settings)
        self.client = client
        self.branch = self.settings.get("infrahub_branch", "main")
        self.mapping = None
        # (rule name, relationship name) of every cardinality-many relationship.
        self._many: set[tuple[str, str]] = set()
        # Serialize SDK access and shared-object lookups across Nornir workers.
        self._lock = threading.RLock()

    def open(self):
        path = self.settings.get("infrahub_mapping")
        if not path:
            raise ValueError("infrahub_mapping must name a YAML mapping file")
        try:
            with Path(path).open() as stream:
                self.mapping = MappingConfig.model_validate(yaml.safe_load(stream))
        except (OSError, yaml.YAMLError) as exc:
            raise ValueError(f"Cannot read Infrahub mapping {path}: {exc}") from exc
        if self.client is None:
            self.client = make_client(self.settings)
        try:
            self.client.branch.get(self.branch)
            for rule in self.mapping.rules:
                schema = self.client.schema.get(kind=rule.kind, branch=self.branch)
                attrs = {a.name: a for a in schema.attributes}
                rels = {r.name: r for r in schema.relationships}
                for name in rule.attributes:
                    if name not in attrs or attrs[name].read_only:
                        raise ValueError(f"{rule.name}: unknown or read-only attribute {name}")
                for name, relationship in rule.relationships.items():
                    if name not in rels:
                        raise ValueError(f"{rule.name}: unknown relationship {name}")
                    if rels[name].cardinality == "many":
                        self._many.add((rule.name, name))
                    peer = self.client.schema.get(kind=relationship.kind, branch=self.branch)
                    target = self.client.schema.get(kind=rels[name].peer, branch=self.branch)
                    compatible_generics = set(getattr(peer, "used_by", None) or []) & set(getattr(target, "used_by", None) or [])
                    if relationship.kind != rels[name].peer and rels[name].peer not in (getattr(peer, "inherit_from", None) or []) and not compatible_generics:
                        raise ValueError(f"{rule.name}: incompatible peer kind for {name}")
                for attribute in schema.attributes:
                    if not attribute.optional and attribute.default_value is None and not attribute.read_only and not attribute.computed_attribute and attribute.name not in rule.attributes:
                        raise ValueError(f"{rule.name}: required attribute {attribute.name} is unmapped")
                for relationship in schema.relationships:
                    if not relationship.optional and relationship.cardinality == "one" and relationship.name not in rule.relationships:
                        raise ValueError(f"{rule.name}: required relationship {relationship.name} is unmapped")
        except Exception as exc:
            raise RuntimeError(f"Infrahub mapping preflight failed: {exc}") from exc

    def sync(self, ctx: SyncContext) -> SyncReport:
        if self.mapping is None:
            raise RuntimeError("InfrahubSink.open() has not been called")
        report = SyncReport(sink=self.name)
        result = ctx.result.model_dump(mode="json")
        result["device_name"] = ctx.device_name
        # Related objects already looked up for this device: every interface row
        # names the same device, every address row one of a few interfaces.
        peers: dict[tuple, Any] = {}
        with self._lock:
            for rule in self.mapping.rules:
                rows = [result["device"]] if rule.collection == "device" else result[rule.collection]
                for index, row in enumerate(rows):
                    scope = {"item": row, "result": result, "settings": dict(ctx.settings), "start_time": ctx.start_time}
                    try:
                        if any(Value(source=path).resolve(scope) != expected for path, expected in rule.when.items()):
                            continue
                        outcome = self._sync_row(rule, scope, peers)
                        key = f"{rule.name}_{outcome}"
                        report.counters[key] = report.counters.get(key, 0) + 1
                        if rule.collection == "device" and outcome == "created":
                            report.device_created = True
                        elif rule.collection == "interfaces":
                            field = "interfaces_created" if outcome == "created" else "interfaces_existing"
                            setattr(report, field, getattr(report, field) + 1)
                        elif rule.collection in ("vrfs", "ip_addresses") and outcome == "created":
                            field = f"{rule.collection}_created"
                            setattr(report, field, getattr(report, field) + 1)
                    except Exception as exc:
                        report.errors.append(f"{rule.name}[{index}]: {exc}")
                        if rule.collection == "ip_addresses":
                            report.ip_addresses_failed += 1
        return report

    def _peer(self, name: str, kind: str, values: dict, peers: dict[tuple, Any]) -> str:
        """The id of the one `kind` node matching `values`, remembered per device."""
        if any(v is None or v == "" for v in values.values()):
            raise ValueError("Identity/relationship filters cannot be empty")
        key = (kind, repr(sorted(values.items())))
        if key not in peers:
            peer = self.client.get(kind=kind, branch=self.branch, raise_when_missing=False, **values)
            if peer is None:  # not remembered: a later rule may create it
                raise ValueError(f"Relationship {name}: no {kind} matches {values}")
            peers[key] = peer.id
        return peers[key]

    def _sync_row(self, rule: Rule, scope: dict, peers: dict[tuple, Any]) -> str:
        data = {name: value.resolve(scope) for name, value in rule.attributes.items()}
        # Unknown values do not erase curated data. Explicit clearing is not supported.
        data = {name: value for name, value in data.items() if value is not None}
        many = set()
        for name, relation in rule.relationships.items():
            values = {key: value.resolve(scope) for key, value in relation.filters.items()}
            if relation.optional and any(v is None or v == "" or v == [] for v in values.values()):
                continue
            lists = [key for key, value in values.items() if isinstance(value, list)]
            if (rule.name, name) in self._many:
                many.add(name)
                if len(lists) > 1:
                    raise ValueError(f"Relationship {name}: only one filter may be a list")
                variants = [{**values, lists[0]: item} for item in values[lists[0]]] if lists else [values]
                data[name] = [self._peer(name, relation.kind, variant, peers) for variant in variants]
            elif lists:
                raise ValueError(f"Relationship {name}: a list filter needs a cardinality-many relationship")
            else:
                data[name] = self._peer(name, relation.kind, values, peers)
        scope = {**scope, "related": {name: data.get(name) for name in rule.relationships}}
        filters = resolve_filters(rule.identity, scope)
        # Many-valued relationships are only editable (and their peers only
        # known) once loaded, so they come back with the node itself.
        extra = {"include": sorted(many)} if many else {}
        node = self.client.get(kind=rule.kind, branch=self.branch, raise_when_missing=False, **extra, **filters)
        if node is not None and not rule.update_existing:
            return "existing"
        if node is None:
            node = self.client.create(kind=rule.kind, branch=self.branch, data=data)
            node.save()
            return "created"
        changed = False
        for name, value in data.items():
            field = getattr(node, name)
            if name in many:
                # Add the missing peers; relationships are never cleared.
                for peer_id in dict.fromkeys(value):
                    if peer_id not in field.peer_ids:
                        field.add(peer_id)
                        changed = True
                continue
            current = field.id if name in rule.relationships else field.value
            comparable = value
            if isinstance(current, (
                ipaddress.IPv4Address, ipaddress.IPv6Address,
                ipaddress.IPv4Interface, ipaddress.IPv6Interface,
                ipaddress.IPv4Network, ipaddress.IPv6Network,
            )):
                comparable = type(current)(value)
            if current != comparable:
                if name in rule.relationships:
                    setattr(node, name, value)
                else:
                    field.value = value
                changed = True
        if changed:
            node.save()
            return "updated"
        return "existing"

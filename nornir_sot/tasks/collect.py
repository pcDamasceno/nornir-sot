"""
collect.py - Collect device facts via NAPALM or Scrapli.

Supports two collection backends:
  - napalm  (default) – uses nornir_napalm
  - scrapli            – uses nornir_scrapli + Genie (preferred) / TextFSM (fallback)
"""

from __future__ import annotations

import json
import logging
import re
import time
from itertools import zip_longest
from pathlib import Path
from typing import Any

from netmiko import BaseConnection
from nornir.core.task import Task
from nornir_napalm.plugins.tasks import napalm_cli, napalm_get

from nornir_sot.operations import (
    CollectParams,
    Facts,
    FirewallPolicies,
    Interfaces,
    InterfacesIP,
    Neighbors,
    Vlans,
    Vrfs,
    brief,
    implements,
    is_timeout,
)
from nornir_sot.operations import unwrap as _unwrap
from nornir_sot.plugins.base import CollectContext
from nornir_sot.schemas import CollectedFacts

logger = logging.getLogger("discovery.collect")


# ── NAPALM collection ────────────────────────────────────────────────
#
# NAPALM is the per-platform layer here, so its operations are registered for
# every platform ("*"): whichever driver the inventory names answers them.


def _patient_session(task: Task) -> None:
    """
    Give each command of a Netmiko-based NAPALM session 60s instead of Netmiko's
    10s. 'display interface' on a large Huawei switch takes longer, and a timed-out
    read leaves output behind that the retry then mistakes for the prompt
    ("Pattern not detected: 'Last physical down time ...'"). napalm-ce does not
    pass optional_args.read_timeout_override on, so it is set on the session.
    Reads still return the moment the prompt appears. A value set in groups.yaml wins.
    """
    session = getattr(task.host.get_connection("napalm", task.nornir.config), "device", None)
    if isinstance(session, BaseConnection):
        session.read_timeout_override = session.read_timeout_override or 60


def _napalm_get(task: Task, getter: str, params: CollectParams) -> Any:
    """One NAPALM getter, retried per max_retries / retry_delay (see settings.yaml)."""
    hostname = task.host.name
    ctx = CollectContext(task, task.host.platform or "", params.settings)
    max_retries, retry_delay = ctx.option("max_retries", 2), ctx.option("retry_delay", 2)
    error = None

    for attempt in range(1, max_retries + 1):
        try:
            _patient_session(task)
            return task.run(task=napalm_get, getters=[getter])[0].result[getter]
        except Exception as e:
            error = _unwrap(e)
            prefix = f"[{hostname}] NAPALM {getter} attempt {attempt}/{max_retries} failed"
            short, full = brief(error), f"{type(error).__name__}: {str(error).strip()}"
            logger.warning(f"{prefix}: {short}")
            if short != full:
                logger.warning(f"{prefix}, full error: {full}", extra={"file_only": True})
            if attempt < max_retries:
                logger.info(f"[{hostname}] Retrying in {retry_delay}s...")
                time.sleep(retry_delay)

    raise RuntimeError(f"NAPALM {getter} failed after {max_retries} attempts: {brief(error)}")


@implements(Facts, "napalm", "*")
def napalm_facts(task: Task, params: CollectParams) -> CollectedFacts:
    return CollectedFacts.from_napalm({"facts": _napalm_get(task, "facts", params)})


@implements(Interfaces, "napalm", "*")
def napalm_interfaces(task: Task, params: CollectParams) -> CollectedFacts:
    return CollectedFacts.from_napalm({"interfaces": _napalm_get(task, "interfaces", params)})


@implements(InterfacesIP, "napalm", "*")
def napalm_interfaces_ip(task: Task, params: CollectParams) -> CollectedFacts:
    addresses = _napalm_get(task, "interfaces_ip", params)
    # No address at all is a failed read (we just logged in to one), and
    # must not be taken as "this device has no addresses".
    # The NX-API driver only reads the default VRF's addresses.
    partial = (task.host.platform or "").lower() == "nxos"
    complete = ["ipv4", "ipv6"] if addresses and not partial else []
    return CollectedFacts.from_napalm({"interfaces_ip": addresses, "complete": complete})


@implements(Neighbors, "napalm", "*")
def napalm_neighbors(task: Task, params: CollectParams) -> CollectedFacts:
    data: dict[str, Any] = {}
    _collect_lldp(task, data)
    # Supplement with CDP neighbors via Scrapli (LLDP takes precedence)
    _enrich_with_cdp(task, data)
    return CollectedFacts.from_napalm(data)


@implements(Vrfs, "napalm", "*")
def napalm_vrfs(task: Task, params: CollectParams) -> CollectedFacts:
    # VRF membership, so IPs land in their real VRF instead of all
    # colliding in the default one.
    data: dict[str, Any] = {}
    _collect_network_instances(task, data)
    _collect_vrf_route_targets(task, data)
    if data.get("network_instances") or data.get("vrf_interfaces"):
        data["complete"] = ["vrfs"]
    return CollectedFacts.from_napalm(data)


@implements(Vlans, "napalm", "*")
def napalm_vlans(task: Task, params: CollectParams) -> CollectedFacts:
    return CollectedFacts.from_napalm({"vlans": _napalm_get(task, "vlans", params)})


@implements(FirewallPolicies, "napalm", "*")
def napalm_firewall_policies(task: Task, params: CollectParams) -> CollectedFacts:
    policies = _napalm_get(task, "firewall_policies", params)
    return CollectedFacts.from_napalm({"firewall_policies": policies})


def _collect_network_instances(task: Task, napalm_data: dict[str, Any]) -> None:
    """
    Best-effort VRF membership via NAPALM's get_network_instances, run as its own
    getter call rather than folded into the main one: a driver that doesn't
    implement it (or a box that errors on it) would otherwise fail the whole
    collection. On any failure the key is simply left absent, and downstream every
    IP stays in the default VRF -- the pre-VRF behaviour.
    """
    hostname = task.host.name
    try:
        result = task.run(task=napalm_get, getters=["network_instances"])
        instances = result[0].result.get("network_instances", {}) or {}
        napalm_data["network_instances"] = instances
        logger.info(f"[{hostname}] NAPALM network_instances: {len(instances)} instance(s)")
    except Exception as e:
        cause = _unwrap(e)
        if isinstance(cause, NotImplementedError):
            # The driver simply has no such getter -- expected, not worth a warning.
            logger.debug(f"[{hostname}] network_instances not supported by driver: {cause}")
            return
        # Anything else (typically a read timeout on a large 'show vrf') means VRF
        # membership is lost for this run, so say so rather than hide it at DEBUG.
        # Not retried: a getter that hit the driver timeout would just hit it again.
        hint = ""
        if is_timeout(cause):
            hint = (
                " -- raise the NAPALM timeout for this platform via "
                "connection_options.napalm.extras.timeout in groups.yaml"
            )
        logger.warning(
            f"[{hostname}] network_instances collection failed, IPs will stay in the "
            f"default VRF: {type(cause).__name__}: {cause}{hint}"
        )


def _collect_lldp(task: Task, napalm_data: dict[str, Any]) -> None:
    """
    Best-effort LLDP neighbours, in a call of their own so that a driver without
    the getter, or a box with LLDP off, does not fail the whole collection.
    """
    try:
        result = task.run(task=napalm_get, getters=["lldp_neighbors"])
        napalm_data["lldp_neighbors"] = result[0].result.get("lldp_neighbors") or {}
    except Exception as e:
        logger.warning(f"[{task.host.name}] LLDP collection failed: {_unwrap(e)}")


# 'show vrf detail' is the Cisco spelling; IOS-XR needs 'all' to list every VRF
# rather than erroring. A platform absent here reports no targets at all.
_RT_COMMANDS = {
    "ios": "show vrf detail",
    "iosxe": "show vrf detail",
    "nxos": "show vrf detail",
    "iosxr": "show vrf all detail",
    "eos": "show bgp instance vrf all",
}

# Header of a per-VRF block: 'VRF CUSTC (VRF Id = 2); default RD 65000:100' on
# IOS/IOS-XE, 'VRF CUSTC; RD 65000:100; VPN ID not set' on IOS-XR. Anchored at
# column 0 so the indented 'VRF label ...' body lines never match, and the name
# must be followed by '(VRF Id' or ';' so IOS-XR's own 'VRF mode: Regular' body
# line is not mistaken for the start of a VRF called "mode:".
_VRF_HEADER_RE = re.compile(r"^VRF\s+(?P<name>[^\s;]+)\s*(?:;|\(VRF Id)")
# 'Import VPN route-target communities' / 'No Export VPN route-target communities'
_RT_SECTION_RE = re.compile(
    r"^\s*(?P<none>No\s+)?(?P<direction>Import|Export)\s+VPN\s+route-target\s+communities",
    re.IGNORECASE,
)
# Targets are listed as 'RT:65000:100', several to a line.
_RT_VALUE_RE = re.compile(r"\bRT:(\S+)")
# The RD on a VRF header: 'VRF X; RD 65000:100; ...' (IOS-XR) or
# 'VRF X (VRF Id = 2); default RD 65000:100; ...' (IOS/IOS-XE).
_VRF_RD_RE = re.compile(r"\bRD\s+(?P<rd>\S+)")
# An interface name inside a 'show vrf detail' Interfaces: block -- starts with a
# letter and carries at least one digit (GigabitEthernet0/0/1/22.99, Et0/1,
# Bundle-Ether1, Loopback0). Filters stray words so the block ends cleanly.
_VRF_MEMBER_RE = re.compile(r"^[A-Za-z][\w./:-]*\d[\w./:-]*$")


def _collect_vrf_route_targets(task: Task, napalm_data: dict[str, Any]) -> None:
    """
    Best-effort import/export route targets per VRF -- NAPALM's
    get_network_instances carries only the RD, not the targets, so they are
    fetched with a per-platform command over the NAPALM session already open.

    Cisco (IOS/IOS-XE/NX-OS/IOS-XR) reports them in the 'show vrf detail'
    address-family blocks; Arista EOS keeps them under 'router bgp', so they come
    from 'show bgp instance vrf all' as JSON instead. A platform with no known
    command, an unparseable reply, or a device with no targets configured simply
    yields nothing and the VRFs are synced without targets -- this never fails
    the collection.

    Result: napalm_data["vrf_route_targets"] =
    {vrf_name: {"import": [...], "export": [...]}}, and (Cisco only)
    napalm_data["vrf_interfaces"] = {vrf_name: [interface, ...]} plus
    napalm_data["vrf_rds"] = {vrf_name: "rd"}, both lifted from the same output.
    """
    hostname = task.host.name
    platform = (task.host.platform or "").lower()
    command = _RT_COMMANDS.get(platform)
    if not command:
        logger.debug(f"[{hostname}] no route-target command for platform '{platform}'")
        return

    try:
        _patient_session(task)

        # eAPI has no '| json' pipe; only the EOS driver takes the json encoding.
        encoding = "json" if platform == "eos" else "text"
        r = task.run(task=napalm_cli, commands=[command], encoding=encoding)
        output = r[0].result[command]
    except Exception as e:
        cause = _unwrap(e)
        hint = ""
        if platform != "eos" and "read_timeout" in str(cause):
            hint = (
                " -- raise connection_options.napalm.extras.optional_args."
                "read_timeout_override for this platform in groups.yaml"
            )
        logger.warning(
            f"[{hostname}] route target collection failed: "
            f"{type(cause).__name__}: {cause}{hint}"
        )
        return

    try:
        if platform == "eos":
            rt_map = _parse_route_targets_eos(output)
        else:
            rt_map = _parse_route_targets_cisco_text(output)
    except Exception as e:
        logger.debug(f"[{hostname}] route targets unparseable from '{command}': {e}")
        return

    napalm_data["vrf_route_targets"] = rt_map
    total = sum(len(v["import"]) + len(v["export"]) for v in rt_map.values())
    logger.info(f"[{hostname}] Route targets: {total} across {len(rt_map)} VRF(s)")

    # VRF membership (which interfaces sit in which VRF) from the SAME output.
    # NAPALM's get_network_instances is the primary source, but its IOS-XR driver
    # returns nothing on the ASR-9906s, so this 'Interfaces:' list is the only way
    # those VRFs -- and their IPs -- reach NetBox instead of all collapsing into
    # the default VRF. EOS membership comes from NAPALM, so skip it there.
    if platform != "eos":
        try:
            vrf_intf_map, vrf_rd_map = _parse_vrf_membership_cisco_text(output)
        except Exception as e:
            logger.debug(f"[{hostname}] VRF membership unparseable from '{command}': {e}")
            vrf_intf_map, vrf_rd_map = {}, {}
        if vrf_intf_map:
            napalm_data["vrf_interfaces"] = vrf_intf_map
            napalm_data["vrf_rds"] = vrf_rd_map
            members = sum(len(v) for v in vrf_intf_map.values())
            logger.info(
                f"[{hostname}] VRF membership from '{command}': {members} "
                f"interface(s) across {len(vrf_intf_map)} VRF(s)"
            )


def _parse_route_targets_eos(payload: dict[str, Any]) -> dict[str, dict[str, list[str]]]:
    """
    Route targets from EOS 'show bgp instance vrf all' as JSON. They live per
    address family under afiSafiConfig, keyed again by the family that carries
    them (mplsVpnV4u, evpn, ...); NetBox route targets are just names, so every
    family is unioned into one import/export pair per VRF.
    """
    rt_map: dict[str, dict[str, list[str]]] = {}
    for vrf_name, vrf_data in (payload.get("vrfs") or {}).items():
        if not isinstance(vrf_data, dict):
            continue
        imports: set[str] = set()
        exports: set[str] = set()
        for af_data in (vrf_data.get("afiSafiConfig") or {}).values():
            if not isinstance(af_data, dict):
                continue
            for group in (af_data.get("routeTargetImports") or {}).values():
                imports.update(str(rt) for rt in group or [])
            for group in (af_data.get("routeTargetExports") or {}).values():
                exports.update(str(rt) for rt in group or [])
        if imports or exports:
            rt_map[vrf_name] = {"import": sorted(imports), "export": sorted(exports)}
    return rt_map


def _parse_vrf_membership_cisco_text(
    output: str,
) -> tuple[dict[str, list[str]], dict[str, str]]:
    """
    Interface membership + RD out of raw 'show vrf detail' text. Each VRF block
    carries an 'Interfaces:' section -- one name per line on IOS-XR, several
    space-separated on IOS/IOS-XE -- that runs until the next 'Address family'
    (or the next VRF); the RD is lifted from the header line.

        VRF CUSTC; RD 65000:100; VPN ID not set
        Interfaces:
          GigabitEthernet0/0/0/1
        Address family IPV4 Unicast
          ...

    A '<not set>' RD (or any value without a ':') is dropped, so a VRF without a
    real distinguisher is not stamped with a fake one.
    """
    intf_map: dict[str, list[str]] = {}
    rd_map: dict[str, str] = {}
    vrf_name: str | None = None
    in_interfaces = False

    for line in (output or "").splitlines():
        header = _VRF_HEADER_RE.match(line)
        if header:
            vrf_name = header.group("name")
            in_interfaces = False
            rd_match = _VRF_RD_RE.search(line)
            if rd_match:
                rd = rd_match.group("rd").rstrip(";")
                if ":" in rd:
                    rd_map[vrf_name] = rd
            continue

        if vrf_name is None:
            continue

        stripped = line.strip()
        if stripped.lower().startswith("interfaces:"):
            in_interfaces = True
            # IOS may list the first interface(s) on the 'Interfaces:' line itself.
            tokens = [t for t in stripped.split(":", 1)[1].split() if _VRF_MEMBER_RE.match(t)]
            if tokens:
                intf_map.setdefault(vrf_name, []).extend(tokens)
            continue

        if in_interfaces:
            tokens = stripped.split()
            if tokens and all(_VRF_MEMBER_RE.match(t) for t in tokens):
                intf_map.setdefault(vrf_name, []).extend(tokens)
                continue
            in_interfaces = False  # a non-interface line ends the block

    return {v: ints for v, ints in intf_map.items() if ints}, rd_map


def _parse_route_targets_cisco_text(output: str) -> dict[str, dict[str, list[str]]]:
    """
    Route targets out of raw 'show vrf detail' text, e.g.

        VRF CUSTC (VRF Id = 2); default RD 65000:100; default VPNID <not set>
        Address family ipv4 unicast (Table ID = 0x2):
          Export VPN route-target communities
            RT:65000:100                 RT:65000:200
          Import VPN route-target communities
            RT:65000:100

    Targets accumulate across address families, because a NetBox VRF carries one
    import/export set rather than one per family. A 'No Import/Export ...' line
    opens no section, so the RT lines of the neighbouring block are not credited
    to the wrong direction.
    """
    rt_map: dict[str, dict[str, set[str]]] = {}
    vrf_name: str | None = None
    direction: str | None = None

    for line in (output or "").splitlines():
        header = _VRF_HEADER_RE.match(line)
        if header:
            vrf_name, direction = header.group("name"), None
            continue

        section = _RT_SECTION_RE.match(line)
        if section:
            direction = None if section.group("none") else section.group("direction").lower()
            continue

        targets = _RT_VALUE_RE.findall(line)
        if targets and vrf_name and direction:
            entry = rt_map.setdefault(vrf_name, {"import": set(), "export": set()})
            entry[direction].update(targets)
        elif not targets and line.strip():
            # Any other body line ('No import route-map', the next address
            # family, ...) ends the list of targets.
            direction = None

    return {
        name: {"import": sorted(dirs["import"]), "export": sorted(dirs["export"])}
        for name, dirs in rt_map.items()
        if dirs["import"] or dirs["export"]
    }


# Platforms with no CDP implementation at all. Asking them costs a second
# (Scrapli) connection whose only possible outcome is the except branch below.
_NO_CDP_PLATFORMS = {"paloalto", "eos"}


def _enrich_with_cdp(task: Task, napalm_data: dict[str, Any]) -> None:
    """
    Supplement NAPALM-collected neighbor data with CDP via Scrapli.
    Runs 'show cdp neighbors detail', parses with Genie/TextFSM, and merges
    any interfaces not already discovered by LLDP into lldp_neighbors /
    lldp_neighbors_detail. LLDP always takes precedence on the same interface.
    Called inline after a successful NAPALM collection.
    """
    from nornir_scrapli.tasks import send_command

    hostname = task.host.name

    if (task.host.platform or "").lower() in _NO_CDP_PLATFORMS:
        logger.debug(f"[{hostname}] CDP enrichment skipped: platform does not run CDP")
        return

    # Not every run asks for the lldp getters; keep CDP working when it didn't.
    lldp = napalm_data.setdefault("lldp_neighbors", {})
    lldp_detail = napalm_data.setdefault("lldp_neighbors_detail", {})

    try:
        r = task.run(task=send_command, command="show cdp neighbors detail", strip_prompt=True)
        parsed, parser = _parse_response(r[0], "show cdp neighbors detail", hostname)
        cdp, cdp_details = _convert_cdp(parsed, parser)

        merged = 0
        for intf, nbrs in cdp.items():
            if intf not in lldp:
                lldp[intf] = nbrs
                lldp_detail[intf] = cdp_details.get(intf, [])
                merged += 1

        logger.info(
            f"[{hostname}] CDP via Scrapli ({parser}): "
            f"{len(cdp)} neighbors found, {merged} merged (not already in LLDP)"
        )
    except Exception as e:
        logger.debug(f"[{hostname}] CDP enrichment skipped: {e}")


# ── Scrapli collection ───────────────────────────────────────────────


def _hostname_from_prompt(task: Task) -> str:
    """
    Hostname from the CLI prompt: 'RP/0/RP0/CPU0:core-rtr01#' → 'core-rtr01'.
    The IOS-XR 'show version' output (and its parsers) carry no hostname.
    """
    try:
        conn = task.host.get_connection("scrapli", task.nornir.config)
        prompt = conn.get_prompt().strip().rstrip("#> ")
        return prompt.rsplit(":", 1)[-1]
    except Exception:
        return ""


def _scrapli_parsed(task: Task, command: str) -> tuple[Any, str]:
    """Send one command over Scrapli; returns (parsed, parser) -- Genie, else TextFSM."""
    from nornir_scrapli.tasks import send_command

    r = task.run(task=send_command, command=command, strip_prompt=True)
    return _parse_response(r[0], command, task.host.name)


# Generic 'show' commands, parsed per Scrapli platform: registered for every
# platform ("*"), so a host pinned to this collector is asked whatever it is.


@implements(Facts, "scrapli", "*")
def scrapli_facts(task: Task, params: CollectParams) -> CollectedFacts:
    hostname = task.host.name
    facts: dict[str, Any] = {}

    try:
        parsed, parser = _scrapli_parsed(task, "show version")
        facts = _convert_facts(parsed, parser, (task.host.platform or "").lower())
        logger.info(f"[{hostname}] show version parsed via {parser}")
    except Exception as e:
        logger.warning(f"[{hostname}] show version failed: {e}")

    # Processing rejects a device without a hostname, and not every platform's
    # 'show version' reports one (IOS-XR) — recover it from the CLI prompt.
    if not facts.get("hostname"):
        prompt_hostname = _hostname_from_prompt(task)
        if prompt_hostname:
            facts["hostname"] = prompt_hostname
            facts["fqdn"] = facts.get("fqdn") or prompt_hostname
            logger.info(f"[{hostname}] hostname taken from CLI prompt: {prompt_hostname}")

    return CollectedFacts.from_napalm({"facts": facts})


@implements(Interfaces, "scrapli", "*")
def scrapli_interfaces(task: Task, params: CollectParams) -> CollectedFacts:
    hostname = task.host.name
    command = (
        "show interface" if "nx" in (task.host.platform or "").lower() else "show interfaces"
    )
    data: dict[str, Any] = {}
    try:
        parsed, parser = _scrapli_parsed(task, command)
        data["interfaces"] = _convert_interfaces(parsed, parser)
        # Arista has no 'show ip interface' template, but carries the primary
        # address here. Replaced per interface where 'show ip interface' parses.
        if parser == "textfsm":
            data["interfaces_ip"] = _interfaces_ip_from_rows(parsed)
        logger.info(
            f"[{hostname}] {command} parsed via {parser}: {len(data['interfaces'])} interfaces"
        )
    except Exception as e:
        logger.warning(f"[{hostname}] {command} failed: {e}")
    return CollectedFacts.from_napalm(data)


@implements(InterfacesIP, "scrapli", "*")
def scrapli_interfaces_ip(task: Task, params: CollectParams) -> CollectedFacts:
    parsed, parser = _scrapli_parsed(task, "show ip interface")
    addresses = _convert_interfaces_ip(parsed, parser)
    # Only IOS lists every VRF and every secondary here; NX-OS and IOS-XR
    # answer for the default VRF alone. IPv6 is never asked for.
    ios = (task.host.platform or "").lower() in ("ios", "iosxe")
    logger.info(f"[{task.host.name}] show ip interface parsed via {parser}: {len(addresses)} IPs")
    return CollectedFacts.from_napalm(
        {"interfaces_ip": addresses, "complete": ["ipv4"] if addresses and ios else []}
    )


@implements(Neighbors, "scrapli", "*")
def scrapli_neighbors(task: Task, params: CollectParams) -> CollectedFacts:
    hostname = task.host.name
    data: dict[str, Any] = {}
    try:
        parsed, parser = _scrapli_parsed(task, "show lldp neighbors detail")
        data["lldp_neighbors"], data["lldp_neighbors_detail"] = _convert_lldp(parsed, parser)
        logger.info(
            f"[{hostname}] show lldp neighbors detail parsed via {parser}: "
            f"{len(data['lldp_neighbors'])} neighbors"
        )
    except Exception as e:
        logger.warning(f"[{hostname}] show lldp neighbors detail failed: {e}")
    _enrich_with_cdp(task, data)
    return CollectedFacts.from_napalm(data)


# ── Parser dispatch ──────────────────────────────────────────────────


def _upper_keys(rows: Any) -> Any:
    """
    TextFSM parsers (scrapli's to_dict and Netmiko's use_textfsm) key rows by
    the template value names lowercased; the converters below use the
    uppercase names as written in the ntc-templates files. Normalize up.
    """
    if isinstance(rows, list):
        return [
            {k.upper(): v for k, v in row.items()} if isinstance(row, dict) else row
            for row in rows
        ]
    return rows


def _first(row: dict, *keys: str) -> str:
    """
    First non-empty value among `keys` in a TextFSM row, flattening the
    single-element lists that List-type template values produce. "" if none set.

    ntc-templates name the same field differently per platform (e.g. the model
    is HARDWARE on ios, PLATFORM on nxos, MODEL on eos), so the converters below
    ask for every spelling in priority order rather than one fixed key.
    """
    for key in keys:
        value = row.get(key)
        if isinstance(value, list):
            value = value[0] if value else ""
        if value:
            return value
    return ""


def _parse_response(result: Any, command: str, hostname: str) -> tuple[Any, str]:
    """
    Try Genie first, fall back to TextFSM.
    Returns (parsed_data, parser_name).

    Scrapli resolves the Genie/TextFSM platform from the connection's platform
    (e.g. cisco_iosxr → cisco_xr templates), so no platform is passed here.
    """
    scrapli_resp = getattr(result, "scrapli_response", None)

    # 1. Try Genie
    if scrapli_resp is not None:
        try:
            parsed = scrapli_resp.genie_parse_output()
            if parsed:
                return parsed, "genie"
        except Exception as e:
            logger.debug(f"[{hostname}] Genie failed for '{command}': {e}")

    # 2. Try TextFSM
    if scrapli_resp is not None:
        try:
            parsed = scrapli_resp.textfsm_parse_output()
            if parsed:
                return _upper_keys(parsed), "textfsm"
        except Exception as e:
            logger.debug(f"[{hostname}] TextFSM failed for '{command}': {e}")

    # 3. Return raw string as last resort
    raw = result.result if hasattr(result, "result") else str(result)
    logger.debug(f"[{hostname}] Both parsers failed for '{command}', returning raw output")
    return raw, "raw"


# ── Converters: Genie/TextFSM → NAPALM format ───────────────────────


def _convert_facts(parsed: Any, parser: str, platform: str) -> dict[str, Any]:
    """Convert Genie dict or TextFSM list to NAPALM facts dict."""
    facts: dict[str, Any] = {
        "hostname": "",
        "model": "Unknown",
        "serial_number": "",
        "os_version": "",
        "vendor": "",
        "fqdn": "",
        "uptime": 0,
    }

    if parser == "genie" and isinstance(parsed, dict):
        # Genie: {"version": {...}} for IOS/NX-OS/EOS
        ver = parsed.get("version", parsed)  # EOS uses top-level keys
        facts["hostname"] = ver.get("hostname", "")
        facts["fqdn"] = ver.get("hostname", "")
        facts["os_version"] = (
            ver.get("version", "")
            or ver.get("software_version", "")
            or ver.get("system_version", "")
        )
        # `x or y or z if cond else w` parses as `(x or y or z) if cond else w`,
        # which dropped platform/chassis whenever hardware was a plain string.
        hardware = ver.get("hardware", "")
        if isinstance(hardware, list):
            hardware = hardware[0] if hardware else ""
        # Chassis first: on IOS-XE Genie's "platform" is the software family
        # ("Virtual XE", "Catalyst L3 Switch"), the model is in "chassis".
        facts["model"] = (
            ver.get("chassis", "") or ver.get("platform", "") or hardware or "Unknown"
        )
        serials = (
            ver.get("chassis_sn", "")
            or ver.get("processor_board_id", "")
            or ver.get("serial_number", "")
        )
        if isinstance(serials, list):
            serials = serials[0] if serials else ""
        facts["serial_number"] = serials or ""

    elif parser == "textfsm" and isinstance(parsed, list) and parsed:
        row = parsed[0]
        # Field names vary by platform: hostname HOSTNAME (ios/nxos; Arista's
        # 'show version' has none, so the caller recovers it from the prompt);
        # version VERSION (ios) / OS (nxos) / IMAGE (eos); model HARDWARE (ios/xr)
        # / PLATFORM (nxos) / MODEL (eos); serial SERIAL (ios/nxos) / SERIAL_NUMBER
        # (eos).
        facts["hostname"] = _first(row, "HOSTNAME")
        facts["fqdn"] = facts["hostname"]
        facts["os_version"] = _first(row, "VERSION", "OS", "IMAGE")
        facts["model"] = _first(row, "HARDWARE", "PLATFORM", "MODEL") or "Unknown"
        facts["serial_number"] = _first(row, "SERIAL", "SERIAL_NUMBER")

    return facts


def _convert_interfaces(parsed: Any, parser: str) -> dict[str, Any]:
    """Convert Genie dict or TextFSM list to NAPALM interfaces dict."""
    interfaces: dict[str, Any] = {}

    if parser == "genie" and isinstance(parsed, dict):
        for name, data in parsed.items():
            enabled = data.get("enabled", True)
            oper = data.get("oper_status", data.get("line_protocol", "")).lower() == "up"
            bw = data.get("bandwidth", 0)
            speed = int(bw) // 1000 if bw else 0  # bandwidth is in kbps → convert to Mbps
            interfaces[name] = {
                "is_enabled": enabled,
                "is_up": oper,
                "description": data.get("description", ""),
                "mac_address": data.get("mac_address", data.get("phys_address", "")),
                "mtu": data.get("mtu", 1500),
                "speed": speed,
            }

    elif parser == "textfsm" and isinstance(parsed, list):
        for row in parsed:
            name = row.get("INTERFACE", "")
            if not name:
                continue
            # A port that is merely unplugged ("down (notconnect)") is enabled.
            link = row.get("LINK_STATUS", "").lower()
            enabled = "admin" not in link and "deleted" not in link
            # cisco_ios calls line protocol PROTOCOL_STATUS; cisco_xr captures
            # it in a value misleadingly named ADMIN_STATE.
            oper = (row.get("PROTOCOL_STATUS") or row.get("ADMIN_STATE") or "").lower() == "up"
            try:
                speed = int(row.get("BANDWIDTH", "0").split()[0]) // 1000
            except (ValueError, IndexError, AttributeError):
                speed = 0
            interfaces[name] = {
                "is_enabled": enabled,
                "is_up": oper,
                "description": row.get("DESCRIPTION", ""),
                # ios/eos/nxos templates report the MAC as MAC_ADDRESS; older
                # ones used ADDRESS/BIA. BIA (burned-in) is the last resort.
                "mac_address": _first(row, "MAC_ADDRESS", "ADDRESS", "BIA"),
                "mtu": int(row.get("MTU", 1500) or 1500),
                "speed": speed,
            }

    return interfaces


def _as_list(value: Any) -> list:
    if isinstance(value, list):
        return list(value)
    return [value] if value else []


def _convert_interfaces_ip(parsed: Any, parser: str) -> dict[str, Any]:
    """Convert Genie dict or TextFSM list to NAPALM interfaces_ip dict."""
    interfaces_ip: dict[str, Any] = {}

    if parser == "genie" and isinstance(parsed, dict):
        # Genie show ip interface keys an address with its mask and repeats both inside:
        # {"GigabitEthernet0/0": {"ipv4": {"10.0.0.1/24": {"ip": "10.0.0.1", "prefix_length": "24"}}}}
        for name, data in parsed.items():
            entry: dict[str, Any] = {}
            ipv4 = data.get("ipv4", {})
            if ipv4:
                entry["ipv4"] = {
                    info.get("ip") or addr.split("/")[0]: {"prefix_length": info.get("prefix_length", 32)}
                    for addr, info in ipv4.items()
                }
            ipv6 = data.get("ipv6", {})
            if ipv6:
                entry["ipv6"] = {
                    info.get("ip") or addr.split("/")[0]: {"prefix_length": info.get("prefix_length", 128)}
                    for addr, info in ipv6.items()
                }
            if entry:
                interfaces_ip[name] = entry

    elif parser == "textfsm" and isinstance(parsed, list):
        for row in parsed:
            name = row.get("INTERFACE", row.get("INTF", ""))
            # Lists on ios/nxos (primary plus secondaries), plain strings on xr,
            # which keeps its secondaries in values of their own.
            ips = _as_list(row.get("IP_ADDRESS", row.get("IPADDR", "")))
            masks = _as_list(row.get("PREFIX_LENGTH", row.get("MASK", "")))
            ips += _as_list(row.get("SEC_IP_ADDRESS"))
            masks += _as_list(row.get("SEC_PREFIX_LENGTH"))
            if not name:
                continue
            for ip, mask in zip_longest(ips, masks):
                if not ip or ip == "unassigned":
                    continue
                # TextFSM typically gives address without prefix - default /32 unless mask given
                try:
                    prefix_len = int(mask) if mask else 32
                except ValueError:
                    prefix_len = 32
                interfaces_ip.setdefault(name, {}).setdefault("ipv4", {})[ip] = {
                    "prefix_length": prefix_len
                }

    return interfaces_ip


def _interfaces_ip_from_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Pull interface IPv4s straight out of the 'show interfaces' rows, so no extra
    command is needed (Arista ships no 'show ip interface' ntc-template at all).
    Handles both shapes the templates produce: a bare IP_ADDRESS plus a separate
    PREFIX_LENGTH (ios/nxos), or an IP_ADDRESS that already carries the mask —
    e.g. "10.0.0.1/24" (eos).
    """
    interfaces_ip: dict[str, Any] = {}
    for row in rows:
        name = row.get("INTERFACE", "")
        ip = row.get("IP_ADDRESS", "")
        if isinstance(ip, list):
            ip = ip[0] if ip else ""
        if not name or not ip or str(ip).lower() == "unassigned":
            continue
        address, _, embedded = str(ip).partition("/")
        raw_len = embedded or row.get("PREFIX_LENGTH", "") or "32"
        try:
            prefix_len = int(raw_len)
        except (ValueError, TypeError):
            prefix_len = 32
        interfaces_ip.setdefault(name, {}).setdefault("ipv4", {})[address] = {
            "prefix_length": prefix_len
        }
    return interfaces_ip


def _convert_lldp(parsed: Any, parser: str) -> tuple[dict[str, list], dict[str, list]]:
    """Convert Genie dict or TextFSM list to NAPALM lldp_neighbors + lldp_neighbors_detail."""
    neighbors: dict[str, list] = {}
    details: dict[str, list] = {}

    if parser == "genie" and isinstance(parsed, dict):
        # Genie: {"interfaces": {"Gi0/0": {"port_id": {"Gi0/1": {"neighbors": {"R2": {...}}}}}}}
        for local_intf, intf_data in parsed.get("interfaces", {}).items():
            for port_id, port_data in intf_data.get("port_id", {}).items():
                for remote_name, nbr_data in port_data.get("neighbors", {}).items():
                    neighbors.setdefault(local_intf, []).append({
                        "hostname": remote_name,
                        "port": port_id,
                    })
                    details.setdefault(local_intf, []).append({
                        "remote_system_name": remote_name,
                        "remote_port_id": port_id,
                        "remote_system_description": nbr_data.get("system_description", ""),
                        "remote_chassis_id": nbr_data.get("chassis_id", ""),
                        "remote_port_description": nbr_data.get("port_description", ""),
                    })

    elif parser == "textfsm" and isinstance(parsed, list):
        for row in parsed:
            local_intf = row.get("LOCAL_INTERFACE", "")
            # Current ntc-templates (ios/eos/nxos) use NEIGHBOR_NAME and
            # NEIGHBOR_DESCRIPTION; keep NEIGHBOR / SYSTEM_* as older fallbacks.
            remote_host = _first(row, "NEIGHBOR_NAME", "NEIGHBOR", "SYSTEM_NAME")
            remote_port = _first(row, "NEIGHBOR_INTERFACE", "PORT_ID")
            if not local_intf or not remote_host:
                continue
            neighbors.setdefault(local_intf, []).append({
                "hostname": remote_host,
                "port": remote_port,
            })
            details.setdefault(local_intf, []).append({
                "remote_system_name": remote_host,
                "remote_port_id": remote_port,
                "remote_system_description": _first(row, "NEIGHBOR_DESCRIPTION", "SYSTEM_DESCRIPTION"),
                "remote_chassis_id": row.get("CHASSIS_ID", ""),
                "remote_port_description": row.get("PORT_DESCRIPTION", ""),
            })

    return neighbors, details


def _convert_cdp(parsed: Any, parser: str) -> tuple[dict[str, list], dict[str, list]]:
    """Convert Genie dict or TextFSM list to NAPALM-style lldp_neighbors + detail from CDP."""
    neighbors: dict[str, list] = {}
    details: dict[str, list] = {}

    if parser == "genie" and isinstance(parsed, dict):
        # Genie: {"index": {1: {"local_interface": "Gi0/0", "device_id": "R2", "port_id": "Gi0/1", ...}}}
        for entry in parsed.get("index", {}).values():
            local_intf = entry.get("local_interface", "")
            remote_host = entry.get("device_id", "").split(".")[0]  # strip domain
            remote_port = entry.get("port_id", "")
            if not local_intf or not remote_host:
                continue
            neighbors.setdefault(local_intf, []).append({
                "hostname": remote_host,
                "port": remote_port,
            })
            details.setdefault(local_intf, []).append({
                "remote_system_name": remote_host,
                "remote_port_id": remote_port,
                "remote_system_description": entry.get("software_version", ""),
                "remote_chassis_id": entry.get("management_addresses", {}).get("ipv4", ""),
                "remote_port_description": entry.get("interface_addresses", {}).get("ipv4", ""),
            })

    elif parser == "textfsm" and isinstance(parsed, list):
        for row in parsed:
            local_intf = row.get("LOCAL_INTERFACE", "")
            remote_host = _first(
                row, "NEIGHBOR_NAME", "NEIGHBOR", "DESTINATION_HOST"
            ).split(".")[0]
            remote_port = _first(row, "NEIGHBOR_INTERFACE", "REMOTE_PORT")
            if not local_intf or not remote_host:
                continue
            neighbors.setdefault(local_intf, []).append({
                "hostname": remote_host,
                "port": remote_port,
            })
            details.setdefault(local_intf, []).append({
                "remote_system_name": remote_host,
                "remote_port_id": remote_port,
                "remote_system_description": _first(
                    row, "NEIGHBOR_DESCRIPTION", "SOFTWARE_VERSION", "CAPABILITIES"
                ),
                "remote_chassis_id": _first(row, "MGMT_ADDRESS", "MANAGEMENT_IP"),
                "remote_port_description": "",
            })

    return neighbors, details


# ── Save raw data ────────────────────────────────────────────────────


def save_raw_data(hostname: str, napalm_data: dict, output_dir: str = "/tmp/netbox_discovery"):
    """Optionally save collected raw data to JSON for debugging."""
    path = Path(output_dir)
    path.mkdir(parents=True, exist_ok=True)
    filepath = path / f"{hostname}_napalm_raw.json"
    filepath.write_text(json.dumps(napalm_data, indent=2, default=str))
    logger.info(f"[{hostname}] Raw data saved to {filepath}")

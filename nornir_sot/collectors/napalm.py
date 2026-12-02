"""
collectors/napalm.py - The NAPALM backend as a plugin.

The thinnest of the three, because NAPALM's getter output *is* the collector
contract's shape (see schemas/facts.py): each operation in tasks/collect.py is
one getter handed to `CollectedFacts.from_napalm`.
"""

from __future__ import annotations

import functools
import importlib.util
import sys

import netmiko.exceptions
from napalm.base.exceptions import ConnectionException

import nornir_sot.tasks.collect  # noqa: F401 - registers the napalm operations
from nornir_sot.operations import OperationCollector

# shortcut: napalm-ce (the Huawei driver, `uv sync --extra huawei`) still imports
# netmiko 3's netmiko.ssh_exception, which netmiko 4 renamed to netmiko.exceptions
# with the same classes. Drop this once napalm-ce imports the new name.
sys.modules.setdefault("netmiko.ssh_exception", netmiko.exceptions)


def _login_without_exit(login):
    """pyaoscx's login, raising NAPALM's ConnectionException where it would exit the process."""

    @functools.wraps(login)
    def wrapper(*args, **kwargs):
        try:
            return login(*args, **kwargs)
        except SystemExit:
            raise ConnectionException(
                "Aruba CX REST login failed: the switch is unreachable, refused the "
                "credentials, or has its REST API disabled"
            ) from None

    return wrapper


# shortcut: pyaoscx 1.x (behind napalm-aruba-cx, `uv sync --extra aruba`) calls
# exit(-1) when a login fails. SystemExit is not an Exception, so it got past
# Nornir's per-host handling and ended the whole run on one unreachable switch.
# Drop this once napalm-aruba-cx moves to a pyaoscx that raises instead.
if importlib.util.find_spec("pyaoscx") is not None:
    import pyaoscx.session

    if not hasattr(pyaoscx.session.login, "__wrapped__"):
        pyaoscx.session.login = _login_without_exit(pyaoscx.session.login)


class NapalmCollector(OperationCollector):
    """Collect with NAPALM drivers, over whatever transport the driver uses."""

    name = "napalm"
    description = "NAPALM getters (facts, interfaces, interfaces_ip, network_instances)"

    # The drivers NAPALM ships, and the community ones this project installs as
    # extras with no other collector for their platform: aoscx (HPE Aruba CX,
    # `--extra aruba`) and huawei (driver `ce`, `--extra huawei`). napalm-panos
    # is not claimed: the paloalto plugin already is, so a firewall reaches
    # NAPALM only by being pinned to it in the inventory.
    platforms = ("ios", "iosxr", "nxos", "nxos_ssh", "eos", "junos", "aoscx", "huawei")

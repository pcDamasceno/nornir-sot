"""
The community NAPALM drivers the inventory's aoscx and huawei groups use
(`uv sync --extra aruba --extra huawei`) load under this project's NAPALM and
netmiko, and the napalm collector is the one those hosts get.
"""

import importlib.util
from pathlib import Path

import pytest
import yaml

import nornir_sot.collectors.napalm  # noqa: F401 - bridges netmiko.ssh_exception for napalm-ce
from nornir_sot.plugins import collectors

GROUPS = yaml.safe_load((Path(__file__).parent.parent / "nornir_sot/inventory/groups.yaml").read_text())


@pytest.mark.parametrize("group,driver,package", [("aoscx", "aoscx", "napalm_aoscx"), ("huawei", "ce", "napalm_ce")])
def test_the_groups_napalm_driver_loads(group, driver, package):
    assert GROUPS[group]["connection_options"]["napalm"]["platform"] == driver
    assert collectors.get("napalm").supports(GROUPS[group]["platform"])
    if importlib.util.find_spec(package) is None:
        pytest.skip(f"{package} is not installed (an optional extra)")
    from napalm import get_network_driver

    # napalm-ce imports netmiko 3's netmiko.ssh_exception: this fails without the bridge.
    get_network_driver(driver)


def test_an_aruba_login_failure_fails_the_host_not_the_run():
    # pyaoscx 1.x calls exit(-1) on a failed login; one switch must not end the run.
    from napalm.base.exceptions import ConnectionException

    from nornir_sot.collectors.napalm import _login_without_exit

    def login(*args, **kwargs):
        exit(-1)

    with pytest.raises(ConnectionException, match="Aruba CX REST login failed"):
        _login_without_exit(login)("https://192.0.2.10/rest/v1/", "u", "p")

    if importlib.util.find_spec("pyaoscx") is None:
        pytest.skip("pyaoscx is not installed (an optional extra)")
    import pyaoscx.session

    assert hasattr(pyaoscx.session.login, "__wrapped__"), "the driver would call the exiting login"

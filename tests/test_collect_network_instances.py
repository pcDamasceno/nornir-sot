"""
Tests for _collect_network_instances' failure handling: a driver error (e.g. an
eAPI read timeout on 'show vrf | json') must never fail the collection, must
leave network_instances absent, and must be reported at WARNING -- not hidden at
DEBUG -- except for drivers that simply don't implement the getter.
"""

import logging
from types import SimpleNamespace

from nornir_sot.operations import is_timeout
from nornir_sot.tasks.collect import _collect_network_instances


class _ConnectionError(Exception):
    """Stand-in for pyeapi.eapilib.ConnectionError (raised from a TimeoutError)."""


def _task_raising(exc: Exception):
    def run(**_kwargs):
        raise exc

    return SimpleNamespace(host=SimpleNamespace(name="PE-EMEA-02"), run=run)


def _eapi_timeout() -> Exception:
    try:
        try:
            raise TimeoutError("The read operation timed out")
        except TimeoutError as inner:
            raise _ConnectionError(
                "Socket error during eAPI connection: The read operation timed out"
            ) from inner
    except _ConnectionError as outer:
        return outer


class TestCollectNetworkInstances:
    def test_timeout_is_warned_with_hint_and_not_raised(self, caplog):
        data: dict = {}
        with caplog.at_level(logging.DEBUG, logger="discovery.collect"):
            _collect_network_instances(_task_raising(_eapi_timeout()), data)

        assert "network_instances" not in data
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "default VRF" in warnings[0].message
        assert "extras.timeout" in warnings[0].message

    def test_not_implemented_stays_at_debug(self, caplog):
        data: dict = {}
        with caplog.at_level(logging.DEBUG, logger="discovery.collect"):
            _collect_network_instances(_task_raising(NotImplementedError()), data)

        assert "network_instances" not in data
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    def test_other_error_warns_without_timeout_hint(self, caplog):
        with caplog.at_level(logging.WARNING, logger="discovery.collect"):
            _collect_network_instances(_task_raising(ValueError("bad json")), {})

        (record,) = caplog.records
        assert "ValueError: bad json" in record.message
        assert "extras.timeout" not in record.message


class TestIsTimeout:
    def test_follows_exception_chain(self):
        assert is_timeout(_eapi_timeout())

    def test_plain_error_is_not_timeout(self):
        assert not is_timeout(ValueError("nope"))

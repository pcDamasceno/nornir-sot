"""Opt-in integration test. Creates and retains an isolated review branch."""
import os
import uuid
from pathlib import Path

import pytest

from nornir_sot.plugins import SyncContext
from nornir_sot.schemas import DiscoveryResult
from nornir_sot.sinks.infrahub import InfrahubSink

pytestmark = pytest.mark.skipif(
    os.getenv("INFRAHUB_LIVE_TEST") != "1", reason="Set INFRAHUB_LIVE_TEST=1 to create test data",
)


def test_create_repeat_and_update():
    from infrahub_sdk import InfrahubClientSync

    client = InfrahubClientSync()
    branch = f"discovery-test-{uuid.uuid4().hex[:12]}"
    client.branch.create(branch_name=branch)
    print(f"Infrahub test branch retained for review: {branch}", flush=True)
    mapping = Path(__file__).resolve().parents[2] / "examples/infrahub/mapping.yaml"
    sink = InfrahubSink({"infrahub_branch": branch, "infrahub_mapping": str(mapping)}, client=client)
    sink.open()
    result = DiscoveryResult.model_validate({
        "device_name": f"SMOKE-{uuid.uuid4().hex[:8]}",
        "device": {"serial_number": "TEST", "os_version": "test-1"},
        "interfaces": [
            {"name": "Ethernet1", "description": "test port", "mtu": 1500},
            {"name": "Loopback0", "is_virtual": True},
        ],
        "ip_addresses": [{"address": "192.0.2.123/32", "interface": "Loopback0"}],
    })
    ctx = SyncContext(result=result)
    first = sink.sync(ctx)
    assert first.succeeded, first.errors
    assert first.device_created and first.interfaces_created == 2
    assert first.ip_addresses_created == 1
    second = sink.sync(ctx)
    assert second.succeeded, second.errors
    assert all(key.endswith("_existing") for key in second.counters)
    result.device.os_version = "test-2"
    third = sink.sync(ctx)
    assert third.succeeded, third.errors
    assert third.counters["devices_updated"] == 1
    node = client.get(kind="DcimDevice", branch=branch, name__value=result.device_name)
    assert node.os_version.value == "test-2"

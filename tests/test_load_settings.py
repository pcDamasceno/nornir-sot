"""
load_settings() merges settings.yaml with environment overrides and normalizes
the NetBox URL. A URL that keeps its trailing slash builds request paths and
error messages like ".../" + "/api/", so the normalization is what stops a
pasted browser URL from reading as a different host than the configured one.
"""

import textwrap

import pytest

from nornir_sot.discovery import load_settings


@pytest.fixture
def settings_file(tmp_path):
    """Write a minimal settings.yaml and return its path."""

    def _write(body: str) -> str:
        path = tmp_path / "settings.yaml"
        path.write_text(textwrap.dedent(body))
        return str(path)

    return _write


@pytest.fixture(autouse=True)
def _clear_netbox_env(monkeypatch):
    """Keep the developer's own NETBOX_* exports out of these assertions."""
    for var in ("NETBOX_URL", "NETBOX_TOKEN", "NETBOX_BRANCH"):
        monkeypatch.delenv(var, raising=False)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://netbox.example.com", "https://netbox.example.com"),
        ("https://netbox.example.com/", "https://netbox.example.com"),
        ("https://netbox.example.com///", "https://netbox.example.com"),
        ("  https://netbox.example.com/  ", "https://netbox.example.com"),
        # A URL with a path prefix keeps the path, loses only the trailing slash.
        ("https://example.com/netbox/", "https://example.com/netbox"),
    ],
)
def test_netbox_url_trailing_slash_stripped_from_env(
    settings_file, monkeypatch, raw, expected
):
    path = settings_file('netbox_url: "https://from-file.example.com"\n')
    monkeypatch.setenv("NETBOX_URL", raw)

    assert load_settings(path)["netbox_url"] == expected


def test_netbox_url_trailing_slash_stripped_from_settings_file(settings_file):
    """Normalization applies to the file too, not just the env override."""
    path = settings_file('netbox_url: "https://netbox.example.com/"\n')

    assert load_settings(path)["netbox_url"] == "https://netbox.example.com"


def test_env_overrides_settings_file(settings_file, monkeypatch):
    path = settings_file('netbox_url: "https://from-file.example.com"\n')
    monkeypatch.setenv("NETBOX_URL", "https://from-env.example.com/")

    assert load_settings(path)["netbox_url"] == "https://from-env.example.com"


def test_missing_netbox_url_is_left_alone(settings_file):
    """No URL configured stays absent, for validate_settings to report."""
    path = settings_file('site_name: "lab"\n')

    assert load_settings(path).get("netbox_url") is None


def test_list_hosts_prints_the_selected_devices_and_opens_no_sink(tmp_path, monkeypatch, capsys):
    import json

    from nornir_sot import discovery

    (tmp_path / "config.yaml").write_text(
        "inventory:\n  plugin: SimpleInventory\n  options:\n"
        "    host_file: hosts.yaml\n    group_file: groups.yaml\n    defaults_file: defaults.yaml\n"
    )
    (tmp_path / "hosts.yaml").write_text(
        "r1: {hostname: 192.0.2.1, groups: [ios]}\n"
        "r2: {hostname: 192.0.2.2, groups: [srlinux]}\n"
        "r3: {hostname: 192.0.2.3, groups: [ios]}\n"
    )
    (tmp_path / "groups.yaml").write_text(
        "ios: {platform: ios}\nsrlinux: {platform: srlinux, data: {collector: netmiko}}\n"
    )
    (tmp_path / "defaults.yaml").write_text("username: u\npassword: p\n")
    (tmp_path / "settings.yaml").write_text("site_name: lab\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("os.environ", {})
    monkeypatch.setattr(discovery, "load_secrets", lambda path: 0)
    monkeypatch.setattr(discovery.sinks, "create", lambda *a: pytest.fail("a sink was opened"))
    monkeypatch.setattr("sys.argv", ["discovery.py", "--hosts", "r1", "r2", "--list-hosts"])

    assert discovery.main() == 0
    assert json.loads(capsys.readouterr().out)["hosts"] == [
        # Not from NetBox: the site is site_name, where the sync would file it.
        {"name": "r1", "address": "192.0.2.1", "platform": "ios", "groups": ["ios"], "site": "lab", "collector": "napalm"},
        {"name": "r2", "address": "192.0.2.2", "platform": "srlinux", "groups": ["srlinux"], "site": "lab", "collector": "netmiko"},
    ]


def test_check_sink_opens_the_destination_with_the_run_options_and_collects_nothing(tmp_path, monkeypatch, capsys):
    import json

    from nornir_sot import discovery

    (tmp_path / "config.yaml").write_text(
        "inventory:\n  plugin: SimpleInventory\n  options:\n"
        "    host_file: hosts.yaml\n    group_file: groups.yaml\n    defaults_file: defaults.yaml\n"
    )
    (tmp_path / "hosts.yaml").write_text("r1: {hostname: 192.0.2.1, groups: [ios]}\n")
    (tmp_path / "groups.yaml").write_text("ios: {platform: ios}\n")
    (tmp_path / "defaults.yaml").write_text("username: u\npassword: p\n")
    (tmp_path / "settings.yaml").write_text("site_name: lab\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("os.environ", {})
    monkeypatch.setattr(discovery, "load_secrets", lambda path: 0)
    opened = []

    class Sink:
        def open(self):
            opened.append("open")

        def close(self):
            opened.append("close")

    monkeypatch.setattr(discovery.sinks, "create", lambda name, settings: opened.append(settings) or Sink())
    monkeypatch.setattr(discovery, "run_validation", lambda *a, **k: pytest.fail("went on to the run"))
    monkeypatch.setattr("sys.argv", [
        "discovery.py", "--to", "infrahub", "--infrahub-branch", "review",
        "--infrahub-mapping", "map.yaml", "--check-sink",
    ])

    assert discovery.main() == 0
    settings, *calls = opened
    assert calls == ["open", "close"]
    assert (settings["sink"], settings["infrahub_branch"], settings["infrahub_mapping"]) == ("infrahub", "review", "map.yaml")
    assert json.loads(capsys.readouterr().out) == {"sink": "infrahub", "ok": True}

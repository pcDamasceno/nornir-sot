"""
The web UI's API: the form mirrors the command line, nothing is served without
the token, secrets go in and never come back out, and a run is recorded so it
can be followed, reviewed and exported.
"""

import json
import stat
import sys
import time

import pytest
from fastapi.testclient import TestClient

from nornir_sot.secret_engines import read_env_file
from nornir_sot.web.server import App, create_app, options, to_argv


@pytest.fixture
def app(tmp_path):
    (tmp_path / "settings.yaml").write_text("# the site\nsite_name: lab\n")
    (tmp_path / "config.yaml").write_text("inventory:\n  options:\n    group_file: groups.yaml\n")
    (tmp_path / "groups.yaml").write_text("ios: {}\nsr-linux: {}\n")
    return App(directory=tmp_path, env_file=tmp_path / ".env")


@pytest.fixture
def client(app):
    return TestClient(
        create_app(app), base_url="http://127.0.0.1:8765", headers={"X-Token": app.token}
    )


def events_of(client, run_id):
    stream = client.get(f"/api/runs/{run_id}/events").text
    return [json.loads(line[6:]) for line in stream.splitlines() if line.startswith("data: {\"")]


# ── The form is the command line ─────────────────────────────────────


def test_every_cli_option_is_offered_except_the_ones_the_ui_sets_itself():
    described = {option["dest"]: option for option in options()}
    assert {"source", "sink", "hosts", "debug", "log_file", "operations"} <= described.keys()
    assert not {"help", "list_plugins", "list_hosts", "json_progress", "output_file"} & described.keys()
    assert described["operations"]["kind"] == "list" and "vrfs" in described["operations"]["choices"]
    assert described["source"]["flag"] == "--from" and "netbox" in described["source"]["choices"]
    # Free text on the command line; here, the plugins that are installed.
    assert {"napalm", "netmiko"} <= set(described["collector"]["choices"])
    assert described["log_file"]["kind"] == "optional" and described["debug"]["kind"] == "flag"
    assert all(option["help"] for option in described.values())


def test_form_values_become_a_command_line():
    assert to_argv(
        {"source": "netbox", "hosts": "r1 r2", "operations": ["vrfs"], "debug": True,
         "log_file": True, "site_name": "", "create_cables": False}
    ) == ["--hosts", "r1", "r2", "--from", "netbox", "--operations", "vrfs", "--debug", "--log-file"]  # fmt: skip


def test_a_value_the_cli_would_reject_is_rejected_with_its_message(client):
    response = client.post("/api/runs", json={"operations": ["routes"]})
    assert response.status_code == 400 and "invalid choice: 'routes'" in response.text


# ── Access ───────────────────────────────────────────────────────────


def test_the_api_needs_the_token_and_the_local_host_name(client):
    assert client.get("/api/state").status_code == 200
    assert client.get("/api/state", headers={"X-Token": "wrong"}).status_code == 403
    assert client.post("/api/secrets", json={"NETBOX_TOKEN": "x"}, headers={"X-Token": ""}).status_code == 403
    # DNS rebinding: the attacker's name resolves here, but it is not our Host.
    assert client.get("/api/state", headers={"Host": "evil.example"}).status_code == 400


# ── Settings ─────────────────────────────────────────────────────────


def test_settings_are_saved_as_text_so_comments_survive(client, app):
    assert client.get("/api/state").json()["settings"] == "# the site\nsite_name: lab\n"
    assert client.post("/api/settings", json={"text": "# the site\nsite_name: prod\n"}).status_code == 200
    assert app.settings_file.read_text() == "# the site\nsite_name: prod\n"


@pytest.mark.parametrize("text", ["site_name: [unclosed", "- just\n- a list\n", ""])
def test_settings_that_would_not_load_are_not_written(client, app, text):
    response = client.post("/api/settings", json={"text": text})
    assert response.status_code == 400 and response.text
    assert "site_name: lab" in app.settings_file.read_text()


# ── Secrets ──────────────────────────────────────────────────────────


def test_secrets_are_written_and_never_read_back(client, app):
    app.env_file.write_text("# mine\nNETBOX_URL=https://nb.example\nNETBOX_TOKEN=\nOTHER=kept\n")
    response = client.post(
        "/api/secrets",
        json={"NETBOX_TOKEN": "s3cr3t 'quoted'", "DEVICE_PASSWORD_SR_LINUX": "pw", "NETBOX_URL": ""},
    )

    assert response.status_code == 200 and "s3cr3t" not in response.text
    assert response.json()["set"]["NETBOX_TOKEN"] is True
    assert "s3cr3t" not in client.get("/api/secrets").text
    # Replaced in place, the rest untouched, an empty value left alone.
    assert app.env_file.read_text() == (
        "# mine\nNETBOX_URL=https://nb.example\nNETBOX_TOKEN='s3cr3t 'quoted''\nOTHER=kept\n"
        "DEVICE_PASSWORD_SR_LINUX='pw'\n"
    )
    assert stat.S_IMODE(app.env_file.stat().st_mode) == 0o600
    # ...and the command line reads back exactly what was typed.
    assert read_env_file(app.env_file)["NETBOX_TOKEN"] == "s3cr3t 'quoted'"


def test_every_inventory_group_can_have_its_own_credentials(client):
    state = client.get("/api/secrets").json()
    assert state["groups"] == [
        {"name": "ios", "username": "DEVICE_USERNAME_IOS", "password": "DEVICE_PASSWORD_IOS"},
        {"name": "sr-linux", "username": "DEVICE_USERNAME_SR_LINUX", "password": "DEVICE_PASSWORD_SR_LINUX"},
    ]
    assert state["set"]["DEVICE_PASSWORD_SR_LINUX"] is False
    # The page draws one input per described secret, hidden when it is one.
    fields = {field["key"]: field["secret"] for field in state["fields"]}
    assert fields["NETBOX_TOKEN"] is True and fields["NETBOX_URL"] is False


@pytest.mark.parametrize("values", [
    {"PYTHONPATH": "/tmp/evil"},                # not a secret nornir-sot reads
    {"NETBOX_TOKEN": "x\nPYTHONPATH=/tmp/evil"},  # a second line smuggled in
    {"NETBOX_TOKEN": 5},
])  # fmt: skip
def test_secrets_that_would_plant_something_else_are_refused(client, app, values):
    assert client.post("/api/secrets", json=values).status_code == 400
    assert not app.env_file.exists()


def test_selecting_an_engine_stores_its_settings_and_hides_its_token(client, app):
    assert client.get("/api/secrets").json()["engine"] == "env"
    response = client.post(
        "/api/secrets/engine",
        json={"engine": "vault", "config": {"VAULT_ADDR": "http://127.0.0.1:1", "VAULT_TOKEN": "hvs.x"}},
    )
    state = response.json()

    assert response.status_code == 200 and "hvs.x" not in response.text
    assert state["engine"] == "vault" and state["error"]  # nothing listens on port 1
    fields = {field["key"]: field for field in state["engines"]["vault"]["fields"]}
    assert fields["VAULT_ADDR"]["value"] == "http://127.0.0.1:1"
    assert fields["VAULT_TOKEN"] == {**fields["VAULT_TOKEN"], "value": "", "set": True}
    assert read_env_file(app.env_file)["SECRET_ENGINE"] == "vault"
    # A secret now goes to the vault, not to .env; it cannot be reached, and says so.
    refused = client.post("/api/secrets", json={"NETBOX_TOKEN": "t"})
    assert refused.status_code == 400 and "NETBOX_TOKEN" not in app.env_file.read_text()

    assert client.post("/api/secrets/engine", json={"engine": "keychain"}).status_code == 400
    assert client.post("/api/secrets/engine", json={"engine": "env", "config": {"PATH": "x"}}).status_code == 400


# ── Devices ──────────────────────────────────────────────────────────


def test_preview_lists_the_devices_or_gives_the_reason(client, app, monkeypatch):
    listing = "import json; print('noise'); print(json.dumps({'hosts': [{'name': 'r1'}]}))"
    seen = []
    monkeypatch.setattr(app, "command", lambda argv: seen.append(argv) or [sys.executable, "-c", listing])
    assert client.post("/api/preview", json={"hosts": "r1"}).json() == {"hosts": [{"name": "r1"}]}
    assert seen == [["--hosts", "r1", "--list-hosts"]]

    failing = (
        "import sys; print('2026-12-01 15:18:24 [INFO] discovery: loading', file=sys.stderr);"
        "print('2026-12-01 15:18:25 [ERROR] discovery: Not in the inventory:\\n  • r9', file=sys.stderr); sys.exit(1)"
    )
    monkeypatch.setattr(app, "command", lambda argv: [sys.executable, "-c", failing])
    response = client.post("/api/preview", json={"hosts": "r9"})
    # The whole last record, over its lines, without the log's prefix.
    assert response.status_code == 400 and response.text == "Not in the inventory:\n  • r9"


def test_check_opens_the_destination_through_the_command_line(client, app, monkeypatch):
    seen = []
    answer = "import json; print(json.dumps({'sink': 'infrahub', 'ok': True}))"
    monkeypatch.setattr(app, "command", lambda argv: seen.append(argv) or [sys.executable, "-c", answer])
    response = client.post("/api/check", json={"sink": "infrahub", "infrahub_branch": "review"})
    assert response.json() == {"sink": "infrahub", "ok": True}
    assert seen == [["--to", "infrahub", "--infrahub-branch", "review", "--check-sink"]]


def test_an_uploaded_csv_is_kept_for_from_path(client, app):
    uploaded = client.post("/api/upload", json={"name": "../../etc/devices list.csv", "text": "\ufeffHost, Mgmt IP\n"}).json()
    path = uploaded["path"]
    assert uploaded["columns"] == ["Host", "Mgmt IP"]  # for the page to map onto --from-columns
    kept = app.directory / "logs" / "ui_uploads"
    assert str(kept) in path and path.endswith("-devices_list.csv")  # never outside the uploads folder
    assert open(path).read() == "\ufeffHost, Mgmt IP\n"
    assert client.post("/api/upload", json={"name": "x.csv"}).status_code == 400
    assert client.post("/api/upload", json={"name": "x.csv", "text": ""}).status_code == 400


def test_column_choices_become_from_columns():
    argv = to_argv({"source": "csv", "from_path": "d.csv", "from_columns": ["name=Host", "ip=Mgmt IP"]})
    assert argv[-3:] == ["--from-columns", "name=Host", "ip=Mgmt IP"]
    with pytest.raises(ValueError, match="expected name"):
        to_argv({"source": "csv", "from_path": "d.csv", "from_columns": ["serial=SN"]})


# ── Runs ─────────────────────────────────────────────────────────────


def test_a_run_is_followed_reviewed_and_exported(client, app, monkeypatch):
    child = (
        "import json, sys;"
        "print('[INFO] starting', file=sys.stderr, flush=True);"
        "print(json.dumps({'host': 'r1', 'state': 'failed', 'step': 'failed', 'progress': 1.0,"
        " 'done': 1, 'failed': 1, 'total': 1, 'running': 0}), flush=True);"
        "print('{\"host\" not json', flush=True);"
        "open(sys.argv[sys.argv.index('--output-file') + 1], 'w').write(json.dumps({'totals': {'failed': 1}}));"
        "sys.exit(3)"
    )
    monkeypatch.setattr(app, "command", lambda argv: [sys.executable, "-c", child, *argv])

    assert client.get("/api/runs").json() == []
    assert client.get("/api/runs/20260101-000000").status_code == 404
    assert client.get("/api/runs/..%2F..%2Fsettings.yaml/log").status_code == 404
    meta = client.post("/api/runs", json={"hosts": "r1", "debug": True}).json()
    assert meta["argv"] == ["--hosts", "r1", "--debug"] and meta["state"] == "running"
    run_id = meta["id"]

    events = events_of(client, run_id)  # follows the live run to its end
    assert events[0] == {"type": "start", "argv": ["--hosts", "r1", "--debug"]}
    assert events[-1] == {"type": "end", "code": 3}
    assert {"type": "log", "line": "[INFO] starting"} in events
    assert {"type": "log", "line": '{"host" not json'} in events
    assert events[2]["type"] == "progress" and events[2]["host"] == "r1"

    for _ in range(50):  # the reader thread records the end just after the last event
        if client.get(f"/api/runs/{run_id}").json()["meta"]["state"] != "running":
            break
        time.sleep(0.05)
    review = client.get(f"/api/runs/{run_id}").json()
    assert review["report"] == {"totals": {"failed": 1}}
    assert {k: review["meta"][k] for k in ("state", "exit_code", "done", "failed", "total")} == {
        "state": "failed", "exit_code": 3, "done": 1, "failed": 1, "total": 1,
    }
    log = client.get(f"/api/runs/{run_id}/log")
    assert log.text == '[INFO] starting\n{"host" not json\n'
    assert f"nornir-sot-{run_id}.log" in log.headers["content-disposition"]
    assert client.get(f"/api/runs/{run_id}/report").json() == {"totals": {"failed": 1}}

    # A server started later still has the run: it is on disk.
    later = TestClient(
        create_app(restarted := App(directory=app.directory, env_file=app.env_file)),
        base_url="http://127.0.0.1:8765", headers={"X-Token": restarted.token},
    )
    assert [run["id"] for run in later.get("/api/runs").json()] == [run_id]
    assert events_of(later, run_id) == events

    # Deleted from the page: gone from the list and from disk.
    assert client.post(f"/api/runs/{run_id}/delete").json() == {}
    assert client.get("/api/runs").json() == [] and not (app.runs_folder / run_id).exists()
    assert client.post(f"/api/runs/{run_id}/delete").status_code == 404


def test_a_running_run_is_not_deleted(client, app, monkeypatch):
    monkeypatch.setattr(app, "command", lambda argv: [sys.executable, "-c", "import time; time.sleep(30)"])
    run_id = client.post("/api/runs", json={}).json()["id"]
    try:
        assert client.post(f"/api/runs/{run_id}/delete").status_code == 400
    finally:
        app.live.process.kill()

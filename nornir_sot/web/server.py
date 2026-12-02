"""
web/server.py - The API behind the nornir-sot web UI.

    nornir-sot-web             # from the directory holding config.yaml / settings.yaml
    python -m nornir_sot.web --port 9000

It prints a URL carrying a token; open it in a browser on this machine. The page
itself is the React app in frontend/, built into web/static/.

What the UI does is what the command line does, nothing more:

  - the run form is discovery.py's own argument parser, described as JSON;
  - "which devices would this run touch" is `discovery.py --list-hosts`;
  - a run is `discovery.py --json-progress` as a child process. Its output is
    kept under logs/ui_runs/<id>/, so a run can be reviewed and exported later;
  - settings.yaml is edited as text, so its comments survive;
  - secrets go to the selected secret engine (secret_engines.py), and are never
    sent back to the browser.

The server listens on 127.0.0.1 and every API call needs the token, so another
site open in the same browser cannot start a run or overwrite a secret. To use
it from another machine, forward the port over SSH. In a container it listens
on 0.0.0.0 (--host) with the port published on the Docker host's 127.0.0.1,
which comes to the same thing; see docker-compose.yml.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import hmac
import io
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from nornir_sot import discovery
from nornir_sot.plugins import collectors, sinks
from nornir_sot.secret_engines import (
    ENGINES,
    EnvFileEngine,
    get_engine,
    read_env_file,
    write_private,
)

STATIC = Path(__file__).with_name("static")

# ── The run form, from the argument parser ───────────────────────────

# Not offered: the UI sets these itself, or they make no sense from a page.
HIDDEN = {"help", "list_plugins", "list_hosts", "check_sink", "json_progress", "output_file"}

# The sections of the form, in the order a run is thought about.
SECTIONS = ["From", "One new device", "To", "Collect", "Logging", "Files", "Other"]
# dest → the section it is shown in. An option missing here still appears,
# under "Other".
GROUPS = {
    "source": "From", "from_path": "From", "from_columns": "From", "hosts": "From",
    "filter_site": "From", "filter_location": "From",
    "filter_platform": "From", "filter_device": "From",
    "device_name": "One new device", "device_ip": "One new device",
    "device_platform": "One new device",
    "sink": "To", "netbox_branch": "To",
    "infrahub_branch": "To", "infrahub_mapping": "To", "site_name": "To", "device_role": "To",
    "create_cables": "To", "no_update_existing": "To",
    "collector": "Collect", "operations": "Collect",
    "debug": "Logging", "log_file": "Logging", "save_raw": "Logging",
    "config": "Files", "settings": "Files",
}  # fmt: skip


def options() -> list[dict[str, Any]]:
    """Every command-line option of discovery.py, described for the form."""
    # The parser takes any name for these two (a plugin's is as valid as a
    # built-in's); the page can offer the ones actually installed.
    installed = {
        "collector": sorted(collectors.available()),
        "sink": sorted(sinks.available()),
    }
    described = []
    for action in discovery.build_parser()._actions:
        if action.dest in HIDDEN or action.help == argparse.SUPPRESS:
            continue
        kind = {0: "flag", "?": "optional", "+": "list"}.get(action.nargs, "text")
        described.append(
            {
                "dest": action.dest,
                "flag": action.option_strings[0],
                "kind": kind,
                "choices": list(action.choices or installed.get(action.dest, ())),
                "help": action.help or "",
                "default": action.default if isinstance(action.default, str) else "",
                "group": GROUPS.get(action.dest, "Other"),
            }
        )
    return sorted(described, key=lambda option: SECTIONS.index(option["group"]))


def to_argv(values: dict[str, Any]) -> list[str]:
    """
    The form's values as a discovery.py command line, checked by its own parser.
    Raises ValueError with the parser's message.
    """
    argv: list[str] = []
    for option in options():
        value = values.get(option["dest"])
        if value in (None, "", [], False):
            continue
        argv.append(option["flag"])
        if option["kind"] == "list":
            argv += [str(v) for v in value] if isinstance(value, list) else str(value).split()
        elif value is not True:
            argv.append(str(value))

    errors = io.StringIO()
    try:
        with contextlib.redirect_stderr(errors):
            discovery.build_parser().parse_args(argv)
    except SystemExit:
        raise ValueError(errors.getvalue().strip().splitlines()[-1]) from None
    return argv


# ── Secrets ──────────────────────────────────────────────────────────

# Described like a secret engine's fields, so the page draws both the same way.
SECRET_FIELDS = (
    {"key": "NETBOX_URL", "label": "NetBox URL", "secret": False},
    {"key": "NETBOX_TOKEN", "label": "NetBox API token", "secret": True},
    {"key": "INFRAHUB_ADDRESS", "label": "Infrahub address", "secret": False},
    {"key": "INFRAHUB_API_TOKEN", "label": "Infrahub API token", "secret": True},
    {"key": "DEVICE_USERNAME", "label": "Device username (every group without its own)", "secret": False},
    {"key": "DEVICE_PASSWORD", "label": "Device password (every group without its own)", "secret": True},
)  # fmt: skip
SECRET_KEYS = tuple(field["key"] for field in SECRET_FIELDS)
# Those, and the per-group credentials (DEVICE_PASSWORD_F5): nothing else may be
# written, so the page cannot be used to plant PATH or PYTHONPATH in the store.
_SECRET_KEY = re.compile(rf"(?:{'|'.join(SECRET_KEYS)}|DEVICE_(?:USERNAME|PASSWORD)_[A-Z0-9_]+)")

# ── Runs ─────────────────────────────────────────────────────────────

_LOG_START = re.compile(r"^\S+ \S+ \[[A-Z]+\] [\w.]+: ")
_RUN_ID = re.compile(r"\d{8}-\d{6}(?:-\d+)?")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Run:
    """One discovery.py child process. Everything it prints is kept in `folder`."""

    def __init__(self, folder: Path, command: list[str], argv: list[str], cwd: Path) -> None:
        self.folder = folder
        self.meta: dict[str, Any] = {
            "id": folder.name, "argv": argv, "started_at": _now(), "finished_at": None,
            "state": "running", "exit_code": None, "done": 0, "failed": 0, "total": 0,
        }  # fmt: skip
        # shortcut: a live run's events are also held in memory for the pages
        # following it; read them back from events.jsonl if runs get that long.
        self.events: list[dict[str, Any]] = []
        self.changed = threading.Condition()
        self._log = (folder / "events.jsonl").open("a")
        self._save_meta()
        self._add({"type": "start", "argv": argv})
        self.process = subprocess.Popen(
            command,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        threading.Thread(target=self._read, daemon=True).start()

    def _save_meta(self) -> None:
        write_private(self.folder / "meta.json", json.dumps(self.meta), 0o644)

    def _add(self, event: dict[str, Any]) -> None:
        with self.changed:
            self.events.append(event)
            self._log.write(json.dumps(event) + "\n")
            self._log.flush()
            self.changed.notify_all()

    def _read(self) -> None:
        for line in self.process.stdout:
            line = line.rstrip("\n")
            event = None
            if line.startswith('{"host"'):  # a --json-progress line; anything else is log
                with contextlib.suppress(ValueError):
                    event = {"type": "progress", **json.loads(line)}
                    self.meta.update({key: event.get(key, 0) for key in ("done", "failed", "total")})
            self._add(event or {"type": "log", "line": line})
        code = self.process.wait()
        self.meta.update(
            finished_at=_now(), exit_code=code, state="finished" if code == 0 else "failed"
        )
        self._save_meta()
        self._add({"type": "end", "code": code})
        self._log.close()

    def follow(self) -> Iterator[dict[str, Any] | None]:
        """Every event from the first, then new ones until the run ends. None: nothing yet."""
        index = 0
        while True:
            with self.changed:
                if index >= len(self.events):
                    self.changed.wait(timeout=15)
                batch = self.events[index:]
                index = len(self.events)
            if not batch:
                yield None
                continue
            yield from batch
            if batch[-1]["type"] == "end":
                return

    def stop(self) -> None:
        # SIGINT, not SIGTERM: discovery.py then cancels the queued hosts and
        # closes its sink, as it does for Ctrl-C.
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGINT)


class App:
    def __init__(self, directory: str | Path = ".", env_file: str | Path = discovery.ENV_FILE):
        self.directory = Path(directory).resolve()
        self.settings_file = self.directory / "settings.yaml"
        self.runs_folder = self.directory / "logs" / "ui_runs"
        self.env_file = Path(env_file)
        self.token = secrets.token_urlsafe(24)
        self.live: Run | None = None
        self._lock = threading.Lock()

    # ── Settings ─────────────────────────────────────────────────────

    def save_settings(self, text: str) -> None:
        try:
            parsed = yaml.safe_load(text)
        except yaml.YAMLError as e:
            raise ValueError(f"Not valid YAML: {e}") from e
        if not isinstance(parsed, dict):
            raise ValueError("settings.yaml must be a mapping of setting: value")
        exists = self.settings_file.exists()
        mode = self.settings_file.stat().st_mode & 0o777 if exists else 0o644
        write_private(self.settings_file, text, mode)

    # ── Secrets ──────────────────────────────────────────────────────

    def _environ(self) -> dict[str, str]:
        """What a run will see: .env, overridden by the real environment."""
        return {**read_env_file(self.env_file), **os.environ}

    def inventory_groups(self) -> list[str]:
        """The groups of the inventory config.yaml points at; each can have its own credentials."""
        try:
            config = yaml.safe_load((self.directory / "config.yaml").read_text())
            group_file = config["inventory"]["options"]["group_file"]
            return sorted(yaml.safe_load((self.directory / group_file).read_text()) or {})
        except (OSError, KeyError, TypeError, yaml.YAMLError):
            return []

    def secrets(self) -> dict[str, Any]:
        """The secret engine, how it is configured, and which secrets are set. Never a secret's value."""
        environ = self._environ()
        name = (environ.get("SECRET_ENGINE") or "env").strip().lower()
        stored: dict[str, str] = {}
        error = None
        try:
            stored = get_engine(self.env_file, environ).read()
        except Exception as e:  # an engine that is misconfigured or unreachable
            error = str(e)

        groups = [
            {
                "name": group,
                "username": f"DEVICE_USERNAME_{group.upper().replace('-', '_')}",
                "password": f"DEVICE_PASSWORD_{group.upper().replace('-', '_')}",
            }
            for group in self.inventory_groups()
        ]
        keys = [*SECRET_KEYS, *(g[field] for g in groups for field in ("username", "password"))]
        return {
            "engine": name,
            "error": error,
            "engines": {
                engine: {
                    "label": description["label"],
                    "fields": [
                        {
                            **field,
                            # A token is reported as set or not; an address is shown.
                            "value": "" if field["secret"] else environ.get(field["key"], ""),
                            "set": bool(environ.get(field["key"])),
                        }
                        for field in description["fields"]
                    ],
                }
                for engine, description in ENGINES.items()
            },
            "fields": SECRET_FIELDS,
            "set": {key: bool(stored.get(key)) for key in keys},
            "groups": groups,
        }

    def save_engine(self, name: str, config: dict[str, str]) -> None:
        """Select the secret engine and store its own settings. These always live in .env."""
        if name not in ENGINES:
            raise ValueError(f"Unknown secret engine '{name}'")
        allowed = {field["key"] for field in ENGINES[name]["fields"]}
        if set(config) - allowed or not all(isinstance(v, str) for v in config.values()):
            raise ValueError(f"'{name}' is configured with: {', '.join(sorted(allowed)) or 'nothing'}")
        values = {"SECRET_ENGINE": name, **{key: value for key, value in config.items() if value}}
        EnvFileEngine(self.env_file).write(values)

    def save_secrets(self, values: dict[str, str]) -> None:
        """Store secrets in the selected engine. An empty value is left as it is."""
        for key, value in values.items():
            if not _SECRET_KEY.fullmatch(key):
                raise ValueError(f"'{key}' is not a secret nornir-sot reads")
            if not isinstance(value, str) or "\n" in value or "\r" in value:
                raise ValueError(f"'{key}' must be a single line of text")
        values = {key: value for key, value in values.items() if value}
        if values:
            try:
                get_engine(self.env_file, self._environ()).write(values)
            except ValueError:
                raise
            except Exception as e:
                raise ValueError(f"The secret engine refused the write: {e}") from e

    # ── Devices ──────────────────────────────────────────────────────

    def command(self, argv: list[str]) -> list[str]:
        return [sys.executable, discovery.__file__, *argv]

    def preview(self, values: dict[str, Any]) -> dict[str, Any]:
        """The devices a run with these options would touch. Connects to none of them."""
        return self._ask([*to_argv(values), "--list-hosts"])

    def check(self, values: dict[str, Any]) -> dict[str, Any]:
        """Open the destination these options name, as a run would. Connects to no device."""
        return self._ask([*to_argv(values), "--check-sink"])

    def _ask(self, argv: list[str]) -> dict[str, Any]:
        """Run discovery.py to its JSON answer; its last log line is the error if it fails."""
        command = self.command(argv)
        try:
            done = subprocess.run(
                command, cwd=self.directory, capture_output=True, text=True, timeout=120
            )
        except subprocess.TimeoutExpired:
            raise ValueError("No answer within 120 seconds (inventory source or destination)") from None
        if done.returncode != 0:
            # The last line of its log is the reason, e.g. "Not in the inventory: r9".
            lines = done.stderr.strip().splitlines() or ["discovery.py failed"]
            # The reason is the last log record, which may run over several lines:
            # from the last line that starts like one, without that start
            # ("2026-12-01 15:18:25 [ERROR] discovery: ").
            start = max((i for i, line in enumerate(lines) if _LOG_START.match(line)), default=len(lines) - 1)
            raise ValueError(_LOG_START.sub("", "\n".join(lines[start:])))
        return json.loads(done.stdout.strip().splitlines()[-1])

    def upload(self, name: str, text: str) -> dict[str, Any]:
        """
        Keep a CSV picked in the page under logs/ui_uploads/, for --from-path.
        Returns its path and its header row, for the page to map onto
        --from-columns. Each upload gets its own name, so a past run's command
        line still names the file it read.
        """
        if not isinstance(text, str) or len(text) > 5_000_000:
            raise ValueError("Pick a CSV file of at most 5 MB")
        # Only the base name, reduced to safe characters: never a path of the caller's choosing.
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", Path(str(name)).name).lstrip(".") or "devices.csv"
        folder = self.directory / "logs" / "ui_uploads"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{safe}"
        header = next(csv.reader(io.StringIO(text.removeprefix("\ufeff"))), [])
        columns = [column.strip() for column in header if column.strip()]
        if not columns:
            raise ValueError("The file has no header row: its first line must name the columns")
        write_private(path, text, 0o600)
        return {"path": str(path), "columns": columns}

    # ── Runs ─────────────────────────────────────────────────────────

    def start(self, values: dict[str, Any]) -> dict[str, Any]:
        argv = to_argv(values)
        with self._lock:
            if self.live and self.live.process.poll() is None:
                raise ValueError("A run is already in progress")
            run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
            folder = self.runs_folder / run_id
            suffix = 1
            while folder.exists():  # two runs within one second
                suffix += 1
                folder = self.runs_folder / f"{run_id}-{suffix}"
            folder.mkdir(parents=True)
            extra = ["--json-progress", "--output-file", str(folder / "report.json")]
            self.live = Run(folder, self.command([*argv, *extra]), argv, self.directory)
            return self.live.meta

    def delete(self, run_id: str) -> None:
        """Forget a run: its log, events and report. Not one still running."""
        folder = self._folder(run_id)
        if self.live and self.live.folder == folder and self.live.process.poll() is None:
            raise ValueError("This run is still going: stop it first")
        shutil.rmtree(folder)
        if self.live and self.live.folder == folder:
            self.live = None

    def _folder(self, run_id: str) -> Path:
        folder = self.runs_folder / run_id
        # The pattern also keeps a crafted id from naming a path outside runs_folder.
        if not _RUN_ID.fullmatch(run_id) or not (folder / "meta.json").exists():
            raise LookupError(run_id)
        return folder

    def meta(self, run_id: str) -> dict[str, Any]:
        if self.live and self.live.folder.name == run_id:
            return self.live.meta
        meta = json.loads((self._folder(run_id) / "meta.json").read_text())
        if meta["state"] == "running":  # its server went away before it ended
            meta["state"] = "interrupted"
        return meta

    def runs(self) -> list[dict[str, Any]]:
        """Every recorded run, newest first."""
        if not self.runs_folder.exists():
            return []
        ids = sorted((f.name for f in self.runs_folder.iterdir()), reverse=True)
        return [self.meta(run_id) for run_id in ids if (self.runs_folder / run_id / "meta.json").exists()]

    def events(self, run_id: str) -> Iterator[dict[str, Any] | None]:
        if self.live and self.live.folder.name == run_id:
            return self.live.follow()
        path = self._folder(run_id) / "events.jsonl"
        return (json.loads(line) for line in path.read_text().splitlines())

    def report(self, run_id: str) -> dict[str, Any] | None:
        """The run's --output-file report; None until a run gets as far as writing one."""
        path = self._folder(run_id) / "report.json"
        return json.loads(path.read_text()) if path.exists() else None

    def log(self, run_id: str) -> str:
        return "".join(e["line"] + "\n" for e in self.events_so_far(run_id) if e["type"] == "log")

    def events_so_far(self, run_id: str) -> list[dict[str, Any]]:
        if self.live and self.live.folder.name == run_id:
            with self.live.changed:
                return list(self.live.events)
        return [event for event in self.events(run_id) if event]


# ── HTTP ─────────────────────────────────────────────────────────────


def create_app(app: App) -> FastAPI:
    def authorized(request: Request) -> None:
        # The header for fetch(); the query for EventSource and downloads,
        # which cannot set one.
        given = request.headers.get("X-Token") or request.query_params.get("token") or ""
        if not hmac.compare_digest(given.encode(), app.token.encode()):
            raise HTTPException(403, "Missing or wrong token: use the URL nornir-sot-web printed")

    api = FastAPI(title="nornir-sot", docs_url=None, redoc_url=None, openapi_url=None)
    # A page on another site can reach this port through a DNS name it
    # controls; it cannot make the browser send our Host.
    api.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @api.exception_handler(ValueError)
    def bad_request(request: Request, error: ValueError):
        return PlainTextResponse(str(error), status_code=400)

    @api.exception_handler(LookupError)
    def not_found(request: Request, error: LookupError):
        return PlainTextResponse("No such run", status_code=404)

    guard = [Depends(authorized)]

    @api.get("/api/state", dependencies=guard)
    def state() -> dict[str, Any]:
        return {
            "options": options(),
            "settings": app.settings_file.read_text() if app.settings_file.exists() else "",
            "settings_file": str(app.settings_file),
            "env_file": str(app.env_file),
        }

    @api.post("/api/settings", dependencies=guard)
    def save_settings(text: str = Body(embed=True)) -> dict[str, Any]:
        app.save_settings(text)
        return {}

    @api.get("/api/secrets", dependencies=guard)
    def get_secrets() -> dict[str, Any]:
        return app.secrets()

    @api.post("/api/secrets", dependencies=guard)
    def save_secrets(values: dict[str, Any]) -> dict[str, Any]:
        app.save_secrets(values)
        return app.secrets()

    @api.post("/api/secrets/engine", dependencies=guard)
    def save_engine(body: dict[str, Any]) -> dict[str, Any]:
        app.save_engine(str(body.get("engine")), body.get("config") or {})
        return app.secrets()

    @api.post("/api/preview", dependencies=guard)
    def preview(values: dict[str, Any]) -> dict[str, Any]:
        return app.preview(values)

    @api.post("/api/check", dependencies=guard)
    def check(values: dict[str, Any]) -> dict[str, Any]:
        return app.check(values)

    @api.post("/api/upload", dependencies=guard)
    def upload(body: dict[str, Any]) -> dict[str, Any]:
        return app.upload(body.get("name", ""), body.get("text"))

    @api.get("/api/runs", dependencies=guard)
    def runs() -> list[dict[str, Any]]:
        return app.runs()

    @api.post("/api/runs", dependencies=guard)
    def start(values: dict[str, Any]) -> dict[str, Any]:
        return app.start(values)

    @api.get("/api/runs/{run_id}", dependencies=guard)
    def run(run_id: str) -> dict[str, Any]:
        return {"meta": app.meta(run_id), "report": app.report(run_id)}

    @api.post("/api/runs/{run_id}/stop", dependencies=guard)
    def stop(run_id: str) -> dict[str, Any]:
        if app.live and app.live.folder.name == run_id:
            app.live.stop()
        return {}

    @api.post("/api/runs/{run_id}/delete", dependencies=guard)
    def delete(run_id: str) -> dict[str, Any]:
        app.delete(run_id)
        return {}

    @api.get("/api/runs/{run_id}/events", dependencies=guard)
    def events(run_id: str) -> StreamingResponse:
        """The run as server-sent events, from its first line; live if it still runs."""
        stream = app.events(run_id)

        def lines() -> Iterator[str]:
            for event in stream:
                # A comment line keeps the connection alive while nothing happens.
                yield f"data: {json.dumps(event)}\n\n" if event else ": waiting\n\n"
            yield "event: close\ndata: {}\n\n"

        return StreamingResponse(lines(), media_type="text/event-stream")

    @api.get("/api/runs/{run_id}/log", dependencies=guard)
    def log(run_id: str) -> PlainTextResponse:
        headers = {"Content-Disposition": f'attachment; filename="nornir-sot-{run_id}.log"'}
        return PlainTextResponse(app.log(run_id), headers=headers)

    @api.get("/api/runs/{run_id}/report", dependencies=guard)
    def report(run_id: str) -> FileResponse:
        if app.report(run_id) is None:
            raise LookupError(run_id)
        path = app.runs_folder / run_id / "report.json"
        return FileResponse(path, filename=f"nornir-sot-{run_id}.json")

    if STATIC.is_dir():
        api.mount("/", StaticFiles(directory=STATIC, html=True))
    else:

        @api.get("/")
        def not_built() -> PlainTextResponse:
            return PlainTextResponse(
                "The page is not built yet. In the repository: "
                "npm --prefix frontend install && npm --prefix frontend run build"
            )

    return api


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Local web UI for nornir-sot")
    parser.add_argument("--port", type=int, default=8765, help="Port to listen on (default 8765)")
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Interface to listen on (default 127.0.0.1). Only for a container: listen "
        "on 0.0.0.0 there and publish the port on the Docker host's 127.0.0.1. The page "
        "still answers only when opened as http://127.0.0.1 or http://localhost.",
    )
    args = parser.parse_args()

    app = App()
    # flush: under Docker or a pipe the URL would otherwise sit in a buffer.
    print(f"nornir-sot UI: http://127.0.0.1:{args.port}/?token={app.token}")
    print(f"Configuration directory: {app.directory}   (Ctrl-C to stop)", flush=True)
    try:
        uvicorn.run(create_app(app), host=args.host, port=args.port, log_level="warning")
    finally:
        if app.live:
            app.live.stop()


if __name__ == "__main__":
    main()

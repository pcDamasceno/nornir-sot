"""
secret_engines.py - Where the run's secrets are kept.

discovery.py reads its secrets from environment variables (NETBOX_TOKEN,
DEVICE_PASSWORD, DEVICE_PASSWORD_<GROUP>, ...). A secret engine is a place those
variables are stored; whichever is selected is read into the environment when a
run starts, without overriding a variable that is really set.

    SECRET_ENGINE=env      the .env file next to discovery.py (the default)
    SECRET_ENGINE=vault    one HashiCorp Vault KV v2 secret, a field per variable

The selection and the engine's own settings (VAULT_ADDR, VAULT_TOKEN, ...) are
themselves read from .env or the environment: something has to hold the key to
the vault.

Adding an engine is a class with read() and write(), and an entry in ENGINES.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import requests

_ENV_LINE = re.compile(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)")


def read_env_file(path: str | Path) -> dict[str, str]:
    """
    KEY=VALUE lines of a .env file. Blank lines and #comments are ignored, a
    leading 'export ' is tolerated, and one layer of surrounding single/double
    quotes is stripped. The first occurrence of a key wins.
    """
    values: dict[str, str] = {}
    if not os.path.isfile(path):
        return values
    for line in Path(path).read_text().splitlines():
        match = None if line.lstrip().startswith("#") else _ENV_LINE.fullmatch(line.strip())
        if not match:
            continue
        value = match[2].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values.setdefault(match[1], value)
    return values


def write_private(path: Path, text: str, mode: int = 0o600) -> None:
    """Replace `path` in one step (a crash never leaves half a file), owner-only by default."""
    temporary = path.with_name(path.name + ".tmp")
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(text)
    os.chmod(temporary, mode)
    try:
        os.replace(temporary, path)
    except OSError:
        # A file bind-mounted into a container cannot be replaced, only rewritten.
        shutil.copyfile(temporary, path)
        os.chmod(path, mode)
        os.unlink(temporary)


class EnvFileEngine:
    """A .env file."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def read(self) -> dict[str, str]:
        return read_env_file(self.path)

    def write(self, values: Mapping[str, str]) -> None:
        """Set variables, keeping every other line of the file."""
        for key, value in values.items():
            if "\n" in value or "\r" in value:
                raise ValueError(f"'{key}' must be a single line of text")
        lines = self.path.read_text().splitlines() if self.path.exists() else []
        written: set[str] = set()
        for index, line in enumerate(lines):
            match = None if line.lstrip().startswith("#") else _ENV_LINE.fullmatch(line.strip())
            if match and match[1] in values:
                # Single quotes: the reader strips one layer, so any value survives.
                lines[index] = f"{match[1]}='{values[match[1]]}'"
                written.add(match[1])
        lines += [f"{key}='{value}'" for key, value in values.items() if key not in written]
        write_private(self.path, "\n".join(lines) + "\n")


class VaultEngine:
    """One HashiCorp Vault KV v2 secret; each variable is a field of it."""

    def __init__(self, address: str, token: str, mount: str = "secret", path: str = "nornir-sot"):
        self.url = f"{address.rstrip('/')}/v1/{mount.strip('/')}/data/{path.strip('/')}"
        self.headers = {"X-Vault-Token": token}
        # VAULT_CACERT is Vault's own variable for a private CA.
        self.verify: str | bool = os.environ.get("VAULT_CACERT") or True

    def read(self) -> dict[str, str]:
        response = requests.get(self.url, headers=self.headers, verify=self.verify, timeout=10)
        if response.status_code == 404:  # nothing stored at this path yet
            return {}
        response.raise_for_status()
        return {key: str(value) for key, value in response.json()["data"]["data"].items()}

    def write(self, values: Mapping[str, str]) -> None:
        # KV v2 replaces the whole secret, so send what is there with the changes.
        response = requests.post(
            self.url,
            headers=self.headers,
            json={"data": {**self.read(), **values}},
            verify=self.verify,
            timeout=10,
        )
        response.raise_for_status()


# name → how the web UI describes it: a label, and the variables that configure it.
ENGINES: dict[str, dict[str, Any]] = {
    "env": {"label": ".env file", "fields": []},
    "vault": {
        "label": "HashiCorp Vault (KV v2)",
        "fields": [
            {"key": "VAULT_ADDR", "label": "Address", "secret": False, "default": ""},
            {"key": "VAULT_TOKEN", "label": "Token", "secret": True, "default": ""},
            {"key": "VAULT_MOUNT", "label": "KV mount", "secret": False, "default": "secret"},
            {"key": "VAULT_PATH", "label": "Secret path", "secret": False, "default": "nornir-sot"},
        ],
    },
}


def get_engine(env_file: str | Path, environ: Mapping[str, str] | None = None):
    """The engine SECRET_ENGINE selects. Raises ValueError when it is not usable as configured."""
    environ = os.environ if environ is None else environ
    name = (environ.get("SECRET_ENGINE") or "env").strip().lower()
    if name == "env":
        return EnvFileEngine(env_file)
    if name == "vault":
        missing = [key for key in ("VAULT_ADDR", "VAULT_TOKEN") if not environ.get(key)]
        if missing:
            raise ValueError(f"SECRET_ENGINE=vault needs {' and '.join(missing)}")
        return VaultEngine(
            environ["VAULT_ADDR"],
            environ["VAULT_TOKEN"],
            environ.get("VAULT_MOUNT") or "secret",
            environ.get("VAULT_PATH") or "nornir-sot",
        )
    raise ValueError(f"Unknown SECRET_ENGINE '{name}' (choose from {', '.join(ENGINES)})")


def load_secrets(env_file: str | Path) -> int:
    """
    Read .env, then the selected engine if it is another one, into os.environ.
    A variable already set is never replaced, so the real environment wins over
    .env, and .env over the engine. Returns how many variables were set.
    """

    def apply(values: Mapping[str, str]) -> int:
        new = {key: value for key, value in values.items() if key not in os.environ}
        os.environ.update(new)
        return len(new)

    loaded = apply(read_env_file(env_file))
    engine = get_engine(env_file)  # .env may be what selects and configures it
    if not isinstance(engine, EnvFileEngine):
        loaded += apply(engine.read())
    return loaded

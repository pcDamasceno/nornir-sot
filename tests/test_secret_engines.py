"""Secret engines: where the variables a run reads are stored, and their precedence."""

import pytest

from nornir_sot import secret_engines
from nornir_sot.secret_engines import EnvFileEngine, VaultEngine, get_engine, load_secrets


class FakeVault:
    """requests.get / requests.post against one KV v2 secret."""

    def __init__(self, data=None):
        self.data, self.calls = data, []

    def get(self, url, headers, **kwargs):
        self.calls.append(("GET", url, headers["X-Vault-Token"]))
        return self._response(404 if self.data is None else 200, {"data": {"data": self.data}})

    def post(self, url, headers, json, **kwargs):
        self.calls.append(("POST", url, headers["X-Vault-Token"]))
        self.data = json["data"]
        return self._response(200, {})

    @staticmethod
    def _response(status, body):
        def raise_for_status():
            if status >= 400:
                raise RuntimeError(f"HTTP {status}")

        return type("Response", (), {"status_code": status, "json": lambda self: body,
                                     "raise_for_status": staticmethod(raise_for_status)})()  # fmt: skip


@pytest.fixture
def vault(monkeypatch):
    fake = FakeVault()
    monkeypatch.setattr(secret_engines.requests, "get", fake.get)
    monkeypatch.setattr(secret_engines.requests, "post", fake.post)
    return fake


def test_env_file_engine_round_trips_any_single_line_value(tmp_path):
    engine = EnvFileEngine(tmp_path / ".env")
    engine.write({"A": "it's \"quoted\" # not a comment", "B": " padded "})
    assert engine.read() == {"A": "it's \"quoted\" # not a comment", "B": " padded "}
    with pytest.raises(ValueError):
        engine.write({"A": "two\nlines"})


def test_vault_engine_merges_into_the_one_secret(vault):
    engine = VaultEngine("https://vault.example/", "hvs.t", mount="kv", path="/net/sot")
    assert engine.read() == {}  # 404: nothing stored yet
    engine.write({"NETBOX_TOKEN": "a"})
    engine.write({"DEVICE_PASSWORD": "b"})
    assert engine.read() == {"NETBOX_TOKEN": "a", "DEVICE_PASSWORD": "b"}
    assert vault.calls[0] == ("GET", "https://vault.example/v1/kv/data/net/sot", "hvs.t")


def test_engine_selection(tmp_path):
    assert isinstance(get_engine(tmp_path / ".env", {}), EnvFileEngine)
    assert isinstance(
        get_engine(tmp_path / ".env", {"SECRET_ENGINE": "Vault", "VAULT_ADDR": "x", "VAULT_TOKEN": "y"}),
        VaultEngine,
    )
    with pytest.raises(ValueError, match="needs VAULT_TOKEN"):
        get_engine(tmp_path / ".env", {"SECRET_ENGINE": "vault", "VAULT_ADDR": "x"})
    with pytest.raises(ValueError, match="Unknown SECRET_ENGINE 'keychain'"):
        get_engine(tmp_path / ".env", {"SECRET_ENGINE": "keychain"})


def test_the_environment_wins_over_env_file_which_wins_over_the_vault(tmp_path, vault, monkeypatch):
    vault.data = {"NETBOX_TOKEN": "from-vault", "DEVICE_PASSWORD": "from-vault", "SITE_NAME": "from-vault"}
    (tmp_path / ".env").write_text(
        "SECRET_ENGINE=vault\nVAULT_ADDR=https://vault.example\nVAULT_TOKEN=hvs.t\nDEVICE_PASSWORD=from-file\nSITE_NAME=from-file\n"
    )
    environ = {"SITE_NAME": "from-shell"}
    monkeypatch.setattr("os.environ", environ)

    assert load_secrets(tmp_path / ".env") == 5
    assert (environ["SITE_NAME"], environ["DEVICE_PASSWORD"], environ["NETBOX_TOKEN"]) == (
        "from-shell", "from-file", "from-vault",
    )  # fmt: skip


def test_a_file_that_cannot_be_replaced_is_rewritten_in_place(tmp_path, monkeypatch):
    # A file bind-mounted into a container: rename onto it fails with EBUSY.
    path = tmp_path / ".env"
    path.write_text("OLD=1\n")
    monkeypatch.setattr("os.replace", lambda *a: (_ for _ in ()).throw(OSError(16, "busy")))
    EnvFileEngine(path).write({"NEW": "2"})
    assert path.read_text() == "OLD=1\nNEW='2'\n"
    assert not (tmp_path / ".env.tmp").exists()
    assert path.stat().st_mode & 0o777 == 0o600

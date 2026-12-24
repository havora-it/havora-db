"""bin/busy-transactions: Auswertung, Ergebnis und Exit-Codes (podman ersetzt)."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
META = yaml.safe_load((ROOT / "module/module.yaml").read_text())
SCRIPT = ROOT / "module/bin/busy-transactions"


def load():
    loader = importlib.machinery.SourceFileLoader("busy", str(SCRIPT))
    spec = importlib.util.spec_from_loader("busy", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_contract():
    assert os.access(SCRIPT, os.X_OK)
    assert META["busy"] == [{"id": "transactions", "kind": "work",
                             "command": ["bin/busy-transactions"], "timeout": "10s"}]
    assert META["restart"]["units"]["havora-db-postgres"] == {"class": "session", "busy": ["transactions"]}
    assert META["restart"]["default"] == "session"


def test_query_excludes_own_and_background():
    query = load().QUERY
    assert "pid <> pg_backend_pid()" in query
    assert "backend_type = 'client backend'" in query
    assert "xact_start IS NOT NULL" in query


@pytest.mark.parametrize("output,expected", [
    ("0 0\n", (0, 0)),
    ("2 1\n", (2, 1)),
    ("\n3 0\n\n", (3, 0)),
])
def test_parse(output, expected):
    assert load().parse(output) == expected


@pytest.mark.parametrize("output", ["", "abc", "1\n", "1 2\n3 4\n"])
def test_parse_unknown(output):
    module = load()
    with pytest.raises(module.Unknown):
        module.parse(output)


def test_result_wording():
    module = load()
    assert module.result(0, 0) == {"busy": False, "reason": "0 laufende Transaktionen", "count": 0}
    assert module.result(1, 0) == {"busy": True, "reason": "1 laufende Transaktion", "count": 1}
    assert module.result(0, 2) == {"busy": False, "count": 0,
                                   "reason": "0 laufende Transaktionen (2 liegengeblieben, nicht gezählt)"}


class Fake:
    """podman: inspect und exec mit festen Antworten."""

    def __init__(self, inspect=(0, "true\n", ""), exec_=(0, "2 0\n", "")):
        self.inspect, self.exec_, self.inputs = inspect, exec_, []

    def __call__(self, user, *args, data=None):
        self.inputs.append((args, data))
        code, out, err = self.inspect if args[0] == "container" else self.exec_
        return subprocess.CompletedProcess(args, code, out, err)


@pytest.fixture
def env(monkeypatch, tmp_path):
    (tmp_path / "postgres.env").write_text("POSTGRES_PASSWORD=geheim\nPGPASSWORD=geheim\n")
    monkeypatch.setenv("HAVORA_HOME", str(tmp_path))
    monkeypatch.setenv("HAVORA_USER", "hv-db")
    return tmp_path


def run(module, fake, monkeypatch, capsys):
    monkeypatch.setattr(module, "podman", fake)
    code = module.main()
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    return code, json.loads(out)


def test_busy(env, monkeypatch, capsys):
    module = load()
    fake = Fake()
    code, out = run(module, fake, monkeypatch, capsys)
    assert code == 1 and out == {"busy": True, "reason": "2 laufende Transaktionen", "count": 2}
    # Passwort nur über stdin, nie in den Argumenten
    args, data = fake.inputs[-1]
    assert data.startswith("geheim\n") and "geheim" not in " ".join(args)


def test_free(env, monkeypatch, capsys):
    module = load()
    assert run(module, Fake(exec_=(0, "0 0\n", "")), monkeypatch, capsys)[0] == 0


@pytest.mark.parametrize("inspect", [(0, "false\n", ""), (125, "", "Error: no such container havora-db-postgres")])
def test_not_running(env, monkeypatch, capsys, inspect):
    code, out = run(load(), Fake(inspect=inspect), monkeypatch, capsys)
    assert code == 0 and out == {"busy": False, "reason": "läuft nicht", "count": 0}


@pytest.mark.parametrize("fake", [
    Fake(inspect=(125, "", "Error: cannot connect")),
    Fake(exec_=(2, "", "psql: error: connection failed")),
    Fake(exec_=(0, "kaputt\n", "")),
])
def test_unknown(env, monkeypatch, capsys, fake):
    code, out = run(load(), fake, monkeypatch, capsys)
    assert code == 2 and out["busy"] is True


def test_timeout(env, monkeypatch, capsys):
    module = load()

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("podman", module.TIMEOUT)
    monkeypatch.setattr(module.pwd, "getpwnam", lambda name: type("P", (), {"pw_uid": 1234}))
    monkeypatch.setattr(module.subprocess, "run", slow)
    assert module.main() == 2
    assert "Zeitüberschreitung" in capsys.readouterr().out


def test_missing_password_is_unknown(env, monkeypatch, capsys):
    (env / "postgres.env").unlink()
    code, _ = run(load(), Fake(), monkeypatch, capsys)
    assert code == 2

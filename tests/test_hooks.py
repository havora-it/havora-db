"""bin/hooks: rotate (postgres_admin) und release (module purge), psql ersetzt."""
import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
META = yaml.safe_load((ROOT / "module/module.yaml").read_text())


def load():
    loader = importlib.machinery.SourceFileLoader("hooks", str(ROOT / "module/bin/hooks"))
    spec = importlib.util.spec_from_loader("hooks", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.fixture
def hooks(monkeypatch, tmp_path):
    module = load()
    calls = []
    answers = {}

    def psql(password, sql):
        calls.append((password, sql))
        for key, value in answers.items():
            if key in sql:
                return value
        return 0, ""
    monkeypatch.setattr(module, "psql", psql)
    monkeypatch.setattr(module, "running", lambda: True)
    (tmp_path / "postgres.env").write_text("POSTGRES_PASSWORD=alt\nPGPASSWORD=alt\n")
    monkeypatch.setenv("HAVORA_HOME", str(tmp_path))
    return module, calls, answers


def run(module, monkeypatch, hook, data, phase=None):
    monkeypatch.setenv("HAVORA_HOOK", hook)
    if phase:
        monkeypatch.setenv("HAVORA_PHASE", phase)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(data) + "\n"))
    module.main()


def test_contract():
    assert META["hooks"] == {"rotate": "bin/hooks", "release": "bin/hooks"}
    assert {"name": "postgres_admin", "type": "password", "rotate": "hook"} in META["secrets"]


def test_rotate_prepare_and_rollback(hooks, monkeypatch):
    module, calls, _ = hooks
    run(module, monkeypatch, "rotate", {"secret": "postgres_admin", "old": "alt", "new": "ne'u"}, "prepare")
    assert calls == [("alt", "ALTER ROLE postgres PASSWORD 'ne''u';\n")]
    calls.clear()
    run(module, monkeypatch, "rotate", {"secret": "postgres_admin", "old": "alt", "new": "neu"}, "rollback")
    assert calls == [("neu", "ALTER ROLE postgres PASSWORD 'alt';\n")]


def test_rollback_after_failed_prepare_logs_in_with_old(hooks, monkeypatch):
    module, calls, answers = hooks
    original = module.psql
    monkeypatch.setattr(module, "psql", lambda p, s: (1, "Anmeldung") if p == "neu" else original(p, s))
    run(module, monkeypatch, "rotate", {"secret": "postgres_admin", "old": "alt", "new": "neu"}, "rollback")
    assert calls == [("alt", "ALTER ROLE postgres PASSWORD 'alt';\n")]


def test_commit_nothing(hooks, monkeypatch):
    module, calls, _ = hooks
    run(module, monkeypatch, "rotate", {"secret": "postgres_admin", "old": "a", "new": "b"}, "commit")
    assert calls == []


def test_release_drops_only_havora_roles(hooks, monkeypatch, capsys):
    module, calls, answers = hooks
    answers["rolname = 'synapse'"] = (0, "1")
    answers["rolname = 'fremd'"] = (0, "")
    run(module, monkeypatch, "release", {"module": "chat", "databases": [
        {"name": "synapse", "engine": "postgres"}, {"name": "fremd", "engine": "postgres"},
        {"name": "piler", "engine": "mariadb"}]})
    sql = [s for _, s in calls]
    assert 'DROP DATABASE IF EXISTS "synapse" WITH (FORCE);\nDROP ROLE IF EXISTS "synapse";\n' in sql
    assert not any("DROP" in s and "fremd" in s for s in sql)
    assert not any("piler" in s for s in sql)
    assert all(p == "alt" for p, _ in calls)
    assert "Rolle fremd: nicht vorhanden bzw. nicht von havora, bleibt" in capsys.readouterr().out


def test_release_failure_exits(hooks, monkeypatch):
    module, _, answers = hooks
    answers["rolname = 'synapse'"] = (0, "1")
    answers["DROP DATABASE"] = (1, "kaputt")
    with pytest.raises(SystemExit, match="Datenbank synapse nicht gelöscht: kaputt"):
        run(module, monkeypatch, "release", {"module": "chat", "databases": [{"name": "synapse", "engine": "postgres"}]})


def test_release_later_when_stopped(hooks, monkeypatch):
    module, calls, _ = hooks
    monkeypatch.setattr(module, "running", lambda: False)
    with pytest.raises(SystemExit) as e:
        run(module, monkeypatch, "release", {"module": "chat", "databases": [{"name": "synapse", "engine": "postgres"}]})
    assert e.value.code == 75 and calls == []


def test_release_drops_runtime_role(hooks, monkeypatch, capsys):
    """Laufzeitrolle (havora-core >= 0.140.0): nach Datenbank und Eigentümer, nur mit Kennzeichen und Namensschema."""
    module, calls, answers = hooks
    answers["rolname = 'books'"] = (0, "1")
    answers["rolname = 'books_runtime'"] = (0, "1")
    answers["rolname = 'rag'"] = (0, "1")
    run(module, monkeypatch, "release", {"module": "books", "databases": [
        {"name": "books", "engine": "postgres", "runtime_user": "books_runtime"},
        {"name": "rag", "engine": "postgres", "runtime_user": "fremd"}]})
    sql = [s for _, s in calls]
    assert sql.index('DROP ROLE IF EXISTS "books_runtime";\n') > sql.index(
        'DROP DATABASE IF EXISTS "books" WITH (FORCE);\nDROP ROLE IF EXISTS "books";\n')
    assert not any("DROP" in s and "fremd" in s for s in sql)
    out = capsys.readouterr().out
    assert "Laufzeitrolle books_runtime gelöscht (Modul books)" in out
    assert "Rolle fremd: nicht vorhanden bzw. nicht von havora, bleibt" in out

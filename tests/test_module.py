"""Modul db: Vertrag, Schema, Templates, Quadlets, Statusprüfung.

Rendert wie havora-core (Jinja2, StrictUndefined, gleiche Globals), aber
ohne dessen Paket: Die CI darf das private freehold-core nicht lesen.
"""
import configparser
import json
import os
import re
import socket
import subprocess
import threading
from pathlib import Path

import jinja2
import jsonschema
import yaml

ROOT = Path(__file__).resolve().parent.parent
MODULE = ROOT / "module"
META = yaml.safe_load((MODULE / "module.yaml").read_text())
SCHEMA = json.loads((MODULE / "schema.json").read_text())
CONFIG = {"customer": {"timezone": "Europe/Berlin"}, "domain": {"primary": "muster.de", "hostnames": {}},
          "db": {"max_connections": 100, "shared_buffers": "128MB"}}
DATABASES = [{"name": "synapse", "module": "chat", "user": "synapse", "secret": "db_synapse",
              "host": "127.0.0.1", "port": 5432},
             {"name": "mas", "module": "chat", "user": "mas", "secret": "db_mas", "host": "127.0.0.1", "port": 5432}]
RULES = ("Notify=healthy", "HealthOnFailure=kill", "Restart=on-failure", "RestartSec=10s", "MemoryHigh=",
         "MemoryMax=", "HealthCmd=")


def render(name, quadlet=False, config=CONFIG, databases=DATABASES):
    e = jinja2.Environment(loader=jinja2.FileSystemLoader(str(MODULE / ("quadlet" if quadlet else "templates"))),
                           undefined=jinja2.StrictUndefined, keep_trailing_newline=True, autoescape=False)
    e.globals.update(config=config, module=META, home="/srv/hv/db", secret=lambda n: f"geheim-{n}",
                     databases=databases)
    return e.get_template(name).render()


def parse(text):
    p = configparser.ConfigParser(strict=False, interpolation=None)
    p.optionxform = str
    p.read_string(text)
    return p


def test_module_contract():
    # Paket havora-postgres (ADR 0030), Modulname, Nutzer und Datasets wie bei havora-db
    assert META["name"] == "db" and META["package"] == "havora-postgres" and META["tier"] == "standard"
    assert META["user"] == "hv-db" and META["requires"] == ["host"]
    datasets = {d["name"]: d.get("properties", {}) for d in META["datasets"]}
    assert datasets == {"db": {}, "db/data": {"recordsize": "16K", "com.sun:auto-snapshot:frequent": "false"}}
    assert META["secrets"] == [{"name": "postgres_admin", "type": "password", "rotate": "hook"}]
    assert {e["template"] for e in META["files"]} == {p.name for p in (MODULE / "templates").iterdir()}
    assert {q["file"] for q in META["quadlets"]} == {p.name for p in (MODULE / "quadlet").iterdir()}
    files = {e["template"]: e for e in META["files"]}
    for entry in META["files"]:
        assert entry["mode"] == "0600" and entry["owner"] == "hv-db"
        assert entry["reload"] == ["havora-db-postgres.service"]
    assert [q["file"] for q in META["quadlets"]] == ["havora-db-postgres.container"]
    # Neue Liste: neu laden (Abgleich ohne Neustart); Umgebung: Neustart
    assert "restart" not in files["databases.j2"] and files["postgres.env.j2"]["restart"] is True
    assert files["databases.j2"]["dest"] == "{{ home }}/accounts/databases"
    assert os.access(MODULE / "bin/status", os.X_OK) and os.access(MODULE / "scripts/accounts", os.X_OK)


def test_schema_defaults():
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    db = SCHEMA["properties"]["db"]
    assert db["properties"]["max_connections"]["default"] == 100
    v = jsonschema.Draft202012Validator(db)
    assert not list(v.iter_errors({"shared_buffers": "512MB"}))
    assert list(v.iter_errors({"shared_buffers": "512"})) and list(v.iter_errors({"foo": 1}))


def test_databases_file():
    text = render("databases.j2")
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    assert lines == ["synapse geheim-db_synapse", "mas geheim-db_mas"]
    assert [line for line in render("databases.j2", databases=[]).splitlines() if not line.startswith("#")] == []
    # Erweiterungen (havora-core >= 0.13.0) als dritte Spalte; ältere Kerne ohne extensions
    dbs = [dict(DATABASES[0], extensions=[]), dict(DATABASES[1], name="rag", secret="db_rag",
                                                    extensions=["vector", "pg_trgm"])]
    lines = [line for line in render("databases.j2", databases=dbs).splitlines() if not line.startswith("#")]
    assert lines == ["synapse geheim-db_synapse", "rag geheim-db_rag vector,pg_trgm"]
    # Laufzeitrolle (havora-core >= 0.140.0): Spalten 4 und 5, ohne Erweiterungen "-"
    dbs = [dict(DATABASES[0], name="books", secret="db_books", extensions=[], runtime_user="books_runtime",
                runtime_secret="db_books_runtime"),
           dict(DATABASES[1], name="rag", secret="db_rag", extensions=["vector"], runtime_user="rag_runtime",
                runtime_secret="db_rag_runtime"),
           dict(DATABASES[1], runtime_user=None, runtime_secret=None)]
    lines = [line for line in render("databases.j2", databases=dbs).splitlines() if not line.startswith("#")]
    assert lines == ["books geheim-db_books - books_runtime geheim-db_books_runtime",
                     "rag geheim-db_rag vector rag_runtime geheim-db_rag_runtime", "mas geheim-db_mas"]
    env = render("postgres.env.j2")
    assert "POSTGRES_PASSWORD=geheim-postgres_admin" in env and "PGPASSWORD=geheim-postgres_admin" in env


def test_quadlet_postgres():
    text = render("havora-db-postgres.container", quadlet=True)
    q = parse(text)
    c, s = q["Container"], q["Service"]
    for rule in RULES:
        assert rule in text, rule
    assert c["Image"] == "registry.havora-it.de/havora-db/postgres:18"
    assert c["ContainerName"] == "havora-db-postgres"
    assert re.findall(r"^PublishPort=(.*)$", text, re.M) == ["127.0.0.1:5432:5432/tcp"]
    assert c["User"] == "999:999" and "UserNS" not in c
    assert c["ReadOnly"] == "true" and c["DropCapability"] == "all" and c["AutoUpdate"] == "registry"
    assert "max_connections=100" in c["Exec"] and "shared_buffers=128MB" in c["Exec"]
    assert "--auth-host=scram-sha-256" in text and "--auth-local=peer" in text
    assert "install -d -o 999 -g 999 -m 0700 %h/data/18" in s["ExecStartPre"]
    assert q["Unit"]["ConditionPathIsMountPoint"] == "%h/data"
    assert "geheim-" not in text


def test_quadlet_accounts():
    q = parse(render("havora-db-postgres.container", quadlet=True))
    sync = "podman exec -u 0 havora-db-postgres sh /usr/local/sbin/havora-db-accounts"
    assert q["Service"]["ExecStartPost"] == sync and q["Service"]["ExecReload"] == sync
    text = render("havora-db-postgres.container", quadlet=True)
    assert "Volume=%h/accounts:/etc/havora:ro" in text


def test_accounts_script_syntax_and_rules():
    subprocess.run(["sh", "-n", str(MODULE / "scripts/accounts")], check=True)
    text = (MODULE / "scripts/accounts").read_text()
    assert "REVOKE ALL ON DATABASE" in text and "LOCALE ''C''" in text and "NOLOGIN" in text
    # Erweiterungen als Superuser in der Datenbank des Moduls, nur bekannte
    assert "pg_available_extensions" in text and 'CREATE EXTENSION IF NOT EXISTS' in text
    assert "while read -r name password extensions runtime runtime_password rest" in text
    # Laufzeitrolle: nichts besitzen, nichts erben, nur CONNECT
    assert "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT" in text
    assert "GRANT CONNECT ON DATABASE :\"name\" TO :\"rt\";" in text
    assert "REVOKE %I FROM %I" in text and '"${name}_runtime"' in text


def run_status(tmp_path, port, state="active", names="synapse x\nmas y\n"):
    (tmp_path / "accounts").mkdir(exist_ok=True)
    (tmp_path / "accounts" / "databases").write_text("# Kommentar\n" + names)
    env = dict(os.environ, HAVORA_HOME=str(tmp_path), HAVORA_DB_PORT=str(port), HAVORA_DB_ACCOUNTS_STATE=state)
    return subprocess.run([str(MODULE / "bin/status")], capture_output=True, text=True, env=env).stdout


def fake_postgres(answer):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def serve():
        conn, _ = srv.accept()
        conn.recv(100)
        conn.sendall(answer)
        conn.close()
    threading.Thread(target=serve, daemon=True).start()
    return srv.getsockname()[1]


def test_status_ok(tmp_path):
    out = run_status(tmp_path, fake_postgres(b"R\0\0\0\x08\0\0\0\x0a"))
    assert out.startswith('0 "Datenbank" databases=2 ') and "synapse, mas" in out


def test_status_accounts_inactive(tmp_path):
    assert run_status(tmp_path, fake_postgres(b"R"), state="failed").startswith('2 "Datenbank"')


def test_status_down(tmp_path):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert "nicht erreichbar" in run_status(tmp_path, port)


def test_transitional_package():
    """havora-db 0.4.0: Übergangspaket, stoppt beim Umstieg von 0.3.0 das alte Valkey."""
    control = (ROOT / "debian/control").read_text()
    assert "Package: havora-postgres" in control and "Package: havora-db" in control
    assert "Replaces: havora-db (<< 0.4.0~)" in control and "Breaks: havora-db (<< 0.4.0~)" in control
    assert "Depends: havora-postgres (= ${source:Version}), havora-valkey" in control
    postinst = ROOT / "debian/havora-db.postinst"
    assert os.access(postinst, os.X_OK)
    text = postinst.read_text()
    assert 'dpkg --compare-versions "$2" lt 0.4.0~' in text
    assert "/etc/containers/systemd/users/$uid/havora-db-valkey.container" in text
    subprocess.run(["sh", "-n", str(postinst)], check=True)

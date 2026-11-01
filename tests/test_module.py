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
          "db": {"max_connections": 100, "shared_buffers": "128MB", "valkey_maxmemory": "160mb"}}
DATABASES = [{"name": "synapse", "module": "chat", "user": "synapse", "secret": "db_synapse",
              "host": "127.0.0.1", "port": 5432},
             {"name": "mas", "module": "chat", "user": "mas", "secret": "db_mas", "host": "127.0.0.1", "port": 5432}]
VALKEY_USERS = [{"module": "dms", "user": "dms", "prefix": "dms:", "patterns": ["/0.celery.pidbox"],
                 "secret": "valkey_dms", "host": "127.0.0.1", "port": 6379},
                {"module": "ai", "user": "ai", "prefix": "ai:", "patterns": [], "secret": "valkey_ai",
                 "host": "127.0.0.1", "port": 6379}]
RULES = ("Notify=healthy", "HealthOnFailure=kill", "Restart=on-failure", "RestartSec=10s", "MemoryHigh=",
         "MemoryMax=", "HealthCmd=")


def render(name, quadlet=False, config=CONFIG, databases=DATABASES, valkey_users=VALKEY_USERS):
    e = jinja2.Environment(loader=jinja2.FileSystemLoader(str(MODULE / ("quadlet" if quadlet else "templates"))),
                           undefined=jinja2.StrictUndefined, keep_trailing_newline=True, autoescape=False)
    e.globals.update(config=config, module=META, home="/srv/hv/db", secret=lambda n: f"geheim-{n}",
                     databases=databases, valkey_users=valkey_users)
    return e.get_template(name).render()


def parse(text):
    p = configparser.ConfigParser(strict=False, interpolation=None)
    p.optionxform = str
    p.read_string(text)
    return p


def test_module_contract():
    assert META["name"] == "db" and META["package"] == "havora-db" and META["tier"] == "base"
    assert META["user"] == "hv-db" and META["requires"] == ["host"]
    datasets = {d["name"]: d.get("properties", {}) for d in META["datasets"]}
    assert datasets == {"db": {}, "db/data": {"recordsize": "16K"}, "db/valkey": {}}
    assert META["secrets"] == [{"name": "postgres_admin", "type": "password"},
                               {"name": "valkey_admin", "type": "token"}]
    assert {e["template"] for e in META["files"]} == {p.name for p in (MODULE / "templates").iterdir()}
    assert {q["file"] for q in META["quadlets"]} == {p.name for p in (MODULE / "quadlet").iterdir()}
    files = {e["template"]: e for e in META["files"]}
    for entry in META["files"]:
        assert entry["mode"] == "0600" and entry["owner"] == "hv-db"
        unit = "havora-db-valkey.service" if entry["template"].startswith("valkey") else "havora-db-postgres.service"
        assert entry["reload"] == [unit]
    # Valkey nur, wenn ein aktives Modul es nennt
    quadlets = {q["file"]: q for q in META["quadlets"]}
    assert quadlets["havora-db-valkey.container"]["when"] == "valkey_users"
    assert files["valkey-users.acl.j2"]["when"] == "valkey_users" == files["valkey.env.j2"]["when"]
    assert "restart" not in files["valkey-users.acl.j2"] and files["valkey.env.j2"]["restart"] is True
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
    assert "while read -r name password extensions rest" in text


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


def test_valkey_acl():
    lines = render("valkey-users.acl.j2").splitlines()
    # Valkey erlaubt in der ACL-Datei weder Kommentare noch Leerzeilen
    assert all(line.startswith("user ") for line in lines), lines
    assert lines[0] == "user default on nopass resetkeys resetchannels -@all +ping"
    assert lines[1] == "user havora on >geheim-valkey_admin ~* &* +@all"
    assert lines[2] == ("user dms on >geheim-valkey_dms resetkeys resetchannels ~dms:* &dms:* "
                        "&dms:/0.celery.pidbox +@all -@admin -@dangerous")
    assert lines[3] == "user ai on >geheim-valkey_ai resetkeys resetchannels ~ai:* &ai:* +@all -@admin -@dangerous"
    assert len(lines) == 4
    assert render("valkey-users.acl.j2", valkey_users=[]).splitlines() == lines[:2]
    bad = [dict(VALKEY_USERS[0], patterns=["a b"])]
    try:
        render("valkey-users.acl.j2", valkey_users=bad)
    except jinja2.UndefinedError as e:
        assert "Leerzeichen" in str(e)
    else:
        raise AssertionError("Muster mit Leerzeichen angenommen")
    assert render("valkey.env.j2").splitlines()[-1] == "REDISCLI_AUTH=geheim-valkey_admin"


def test_quadlet_valkey():
    text = render("havora-db-valkey.container", quadlet=True)
    q = parse(text)
    c, s = q["Container"], q["Service"]
    for rule in RULES:
        assert rule in text, rule
    assert c["Image"] == "registry.havora-it.de/havora-db/valkey:9.1"
    assert c["ContainerName"] == "havora-db-valkey"
    assert re.findall(r"^PublishPort=(.*)$", text, re.M) == ["127.0.0.1:6379:6379/tcp"]
    assert c["User"] == "0:0" and c["Entrypoint"] == "valkey-server"
    assert c["ReadOnly"] == "true" and c["DropCapability"] == "all" and c["AutoUpdate"] == "registry"
    assert "--aclfile /etc/havora/users.acl" in c["Exec"] and "--maxmemory 160mb" in c["Exec"]
    assert "--maxmemory-policy volatile-lru" in c["Exec"] and "--appendonly yes" in c["Exec"]
    assert "Volume=%h/valkey/acl:/etc/havora:ro" in text
    assert "acl load" in s["ExecReload"] and q["Unit"]["ConditionPathIsMountPoint"] == "%h/valkey"
    assert "geheim-" not in text


def run_valkey_status(tmp_path, port, users=None):
    if users is not None:
        (tmp_path / "valkey" / "acl").mkdir(parents=True, exist_ok=True)
        (tmp_path / "valkey" / "acl" / "users.acl").write_text(
            "user default on nopass -@all +ping\nuser havora on >x ~* &* +@all\n"
            + "".join(f"user {u} on >x ~{u}:* +@all\n" for u in users))
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    pg = s.getsockname()[1]
    s.close()
    (tmp_path / "accounts").mkdir(exist_ok=True)
    (tmp_path / "accounts" / "databases").write_text("")
    env = dict(os.environ, HAVORA_HOME=str(tmp_path), HAVORA_DB_PORT=str(pg), HAVORA_VALKEY_PORT=str(port),
               HAVORA_DB_ACCOUNTS_STATE="active")
    out = subprocess.run([str(MODULE / "bin/status")], capture_output=True, text=True, env=env).stdout
    return [line for line in out.splitlines() if '"Valkey"' in line]


def test_status_valkey(tmp_path):
    assert run_valkey_status(tmp_path, 1) == []
    lines = run_valkey_status(tmp_path, fake_postgres(b"+PONG\r\n"), ["dms"])
    assert lines == ['0 "Valkey" users=1 Valkey bereit, Nutzer der Module: dms']
    assert run_valkey_status(tmp_path, fake_postgres(b"-NOPERM\r\n"), ["dms"])[0].startswith('2 "Valkey"')

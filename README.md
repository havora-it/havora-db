# havora-db

Repo `freehold-db` (interner Codename, siehe `freehold-docs/architektur/repos.md`).

Gemeinsames PostgreSQL mit pgvector von Havora Workspace, Basismodul `db` für `havora` (CLAUDE.md: „gemeinsames PostgreSQL mit pgvector, je Anwendung eigene DB“). Image `havora-db/postgres` aus `freehold-images` (offizielles `postgres:18-trixie` plus pgvector aus dem PGDG-Repo). Dazu ab 0.3.0 ein gemeinsames Valkey (Image `havora-db/valkey`, offizielles `valkey/valkey:<version>-trixie`), aber nur, solange ein aktives Modul es nennt (erstes Modul: havora-dms mit Paperless-ngx).

Stand 0.3.0:
- PostgreSQL 18 läuft rootless im Container `havora-db-postgres` des Dienstnutzers `hv-db`, nur auf `127.0.0.1:5432`.
- Jedes Modul bekommt seine eigene Datenbank mit eigener Rolle und eigenem Passwort; fremde Datenbanken sind ihm verschlossen.
- Aktiv, sobald das Paket installiert ist (Basismodul), z. B. als Abhängigkeit von havora-chat.

## Was `havora apply` einrichtet

| Was | Wo |
|---|---|
| Home von `hv-db`: Umgebung, Liste der Datenbanken, Podman-Speicher | `<pool>/hv/db` → `/srv/hv/db` |
| Datenverzeichnis (`/var/lib/postgresql`, darin `18/docker`) | `<pool>/hv/db/data` (recordsize 16K) |
| Passwort des Superusers `postgres` (Secret `postgres_admin`) | `/srv/hv/db/postgres.env` (0600) |
| Datenbanken aller aktiven Module mit Passwort (`databases`, havora-core ≥ 0.12.1) | `/srv/hv/db/accounts/databases` (0600) |
| Quadlet | `/etc/containers/systemd/users/<UID>/havora-db-postgres.container` |
| Valkey (nur mit `valkey` in einem aktiven Modul): Append-Only-Datei, ACL | `<pool>/hv/db/valkey` → `/srv/hv/db/valkey` (`data/`, `acl/users.acl` 0600) |
| Passwort des Verwaltungsnutzers `havora` in Valkey (Secret `valkey_admin`) | `/srv/hv/db/valkey.env` (0600) |
| Quadlet Valkey | `…/havora-db-valkey.container` |
| Dienst in `havora status`: „Valkey“ (nur mit Valkey) | `module/bin/status` |
| Dienst in `havora status`: „Datenbank“ | `module/bin/status` |

## Datenbanken der Module (Schnittstelle)

Ein Modul nennt seine Datenbanken in `module.yaml` und hängt von `db` ab (havora-core ≥ 0.12.1, README von havora-core):

```yaml
requires: [host, db]
databases: [synapse, mas]
```

- `havora apply` erzeugt je Datenbank das Passwort `db_<name>` und schreibt die Liste nach `/srv/hv/db/accounts/databases`. Abgeglichen wird mit `scripts/accounts` per `podman exec` im Container: als `ExecStartPost` nach jedem Start (der Dienst gilt erst danach als bereit, Module starten also nie vor ihren Datenbanken) und als `ExecReload`, wenn sich die Liste ändert (ohne Neustart, vor den Containern späterer Module). Ein separater Einmal-Container lief asynchron (`Wants=`) und hätte Synapse beim ersten `apply` scheitern lassen (im E2E gesehen).
- Je Eintrag: Rolle `<name>` (LOGIN, ohne Sonderrechte, Passwort scram-sha-256, Kommentar `havora`), Datenbank `<name>` mit der Rolle als Eigentümer, `UTF8`, Sortierung `C` (Synapse verlangt sie; einheitlich für alle). `CONNECT`/`TEMP` nur für die Rolle, `PUBLIC` hat keinen Zugang.
- Rollen mit Kennzeichen, die kein aktives Modul mehr nennt, bekommen `NOLOGIN`; die Daten bleiben.
- Im Modul liefert `database()` Name, Nutzer, Passwort, Host `127.0.0.1` und Port 5432. Container erreichen den Host über `Network=pasta:--map-host-loopback,169.254.1.3` unter `169.254.1.3:5432`.
- **Erweiterungen, z. B. pgvector** (ab 0.2.0, havora-core ≥ 0.13.0): `vector` ist im Image, aber nicht „trusted“: `CREATE EXTENSION vector` darf nur der Superuser. Ein Modul fordert sie an, havora-db legt sie als Superuser in dessen Datenbank an (`CREATE EXTENSION IF NOT EXISTS`, bei jedem Abgleich); die Rolle des Moduls bekommt keine Sonderrechte:

  ```yaml
  databases: [{name: rag, extensions: [vector]}]
  ```

  In der Liste steht sie als dritte Spalte (`rag <passwort> vector`). Eine Erweiterung, die das Image nicht kennt (`pg_available_extensions`), steht als `FEHLER Datenbank <name>: Erweiterung …` im Journal (`havora logs db-postgres`); die übrigen Datenbanken gehen trotzdem in Betrieb. Entfernt wird eine Erweiterung nie (Daten könnten daran hängen).

## Valkey der Module (Schnittstelle, ab 0.3.0)

Ein Modul, das einen Schlüssel-Wert-Speicher braucht (Broker für Celery, Cache), nennt ihn in `module.yaml` (havora-core ≥ 0.21.0, README von havora-core):

```yaml
requires: [host, db]
valkey:
  patterns: [/0.celery.pidbox]   # optional: PSUBSCRIBE-Muster ohne Präfix
```

- Valkey läuft nur, solange mindestens ein aktives Modul `valkey` nennt (`when: valkey_users` an Quadlet und Dateien). Verschwindet das letzte, entfernt `apply` das Quadlet; das Dataset bleibt.
- Je Modul ein ACL-Nutzer `<modul>` mit Passwort `valkey_<modul>`: nur Schlüssel `<modul>:*` und Kanäle `<modul>:*` (plus die genannten Muster wörtlich, weil Valkey bei `PSUBSCRIBE` keine Muster-Teilmengen prüft), alle Befehle außer `@admin` und `@dangerous` (`FLUSHALL`, `FLUSHDB`, `KEYS`, `CONFIG`, `DEBUG` …). Ein Modul sieht und löscht also keine Daten anderer Module. Der Client muss das Präfix setzen (Paperless: `PAPERLESS_REDIS_PREFIX=dms:`).
- `default` ohne Passwort darf nur `PING` (Healthcheck), `havora` (Secret `valkey_admin`) alles; Neuladen nach einer geänderten Nutzerliste per `ACL LOAD` ohne Neustart (prüft die ganze Datei und behält bei einem Fehler die alte).
- Die ACL-Datei darf keine Kommentare und Leerzeilen enthalten (Valkey bricht sonst den Start ab); das Template schreibt nur `user`-Zeilen.
- Persistenz: Append-Only-Datei (`appendfsync everysec`), dazu die RDB-Snapshots nach der Vorgabe von Valkey, damit Aufträge in der Warteschlange einen Neustart überstehen. `maxmemory` (`db.valkey_maxmemory`, Standard `160mb`) mit `volatile-lru`: verdrängt werden nur Schlüssel mit Ablaufzeit (Cache), nie Aufträge.
- Container: läuft als root des Containers, also als `hv-db` ohne Capabilities (liest die ACL-Datei 0600 selbst, auch bei `ACL LOAD`), `valkey-server` direkt statt des Entrypoints, `ReadOnly=true`, `NoNewPrivileges`, `DropCapability=all`; `MemoryHigh=192M`, `MemoryMax=256M`.
- Port 6379 nur auf 127.0.0.1; havora-firewall gibt ihn nie öffentlich frei. Container der Module erreichen ihn über `169.254.1.3:6379` (`Network=pasta:--map-host-loopback,169.254.1.3`).

## Container

- `User=999:999` (UID des Images, ein subuid von `hv-db`), ohne `UserNS=keep-id` (kopiert beim ersten Start alle Schichten, auf ZFS mehrere Minuten). Das Dataset bleibt `hv-db` (0751); nur `18/` darin gehört 999 (`ExecStartPre` mit `podman unshare install -d`).
- `ReadOnly=true`, `NoNewPrivileges`, `DropCapability=all`, Tmpfs für `/var/run/postgresql` und `/tmp`.
- Einrichtung: lokal nur `peer`, über TCP nur Passwort (`POSTGRES_INITDB_ARGS`). Einstellungen per `-c`: `max_connections`, `shared_buffers` aus der Antwortdatei.
- Healthcheck `pg_isready`, `Notify=healthy`, `HealthOnFailure=kill`, `Restart=on-failure`, `RestartSec=10s`; `MemoryHigh=768M`, `MemoryMax=1G`; `TimeoutStopSec=120` für ein sauberes Herunterfahren.

## Antwortdatei

```yaml
db:
  max_connections: 100     # alle Module zusammen
  shared_buffers: 128MB    # der ZFS-ARC puffert zusätzlich
  valkey_maxmemory: 160mb  # nur mit Valkey; unter MemoryHigh (192M) bleiben
```

## Sicherung

Replikation (bashclub-zsync) und Update-Snapshots erfassen `db/data` wie jedes Dataset. Ein Snapshot einer laufenden Datenbank ist absturzkonsistent (wie nach Stromausfall; PostgreSQL stellt per WAL wieder her). Logische Dumps je Datenbank sind offen.

## Bauen und testen

```
tests/run-in-container.sh          # Lint, pytest, Paketbau, lintian, Installationstest (SUITE=trixie)
```

E2E zusammen mit havora-chat (`freehold-chat/tests/vm`).

## Offen

- Logische Dumps (`pg_dump`) je Datenbank als Timer, Wiederherstellung einzelner Datenbanken.
- Hauptversion wechseln (pg_upgrade bzw. Dump/Restore) als geführter Ablauf.
- Valkey: Verdrängung bei vollem Speicher nur über `volatile-lru`; ein Modul, das Aufträge ohne Ablaufzeit anhäuft, füllt `maxmemory`, dann lehnt Valkey Schreibzugriffe ab (Dienst „Valkey“ zeigt das noch nicht).

Lizenz: AGPL-3.0-or-later.

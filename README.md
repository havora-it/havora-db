# havora-postgres

Repo `freehold-db` (interner Codename, siehe `freehold-docs/architektur/repos.md`).

Gemeinsames PostgreSQL mit pgvector von Havora Workspace, Basismodul `db` für `havora` (CLAUDE.md: „gemeinsames PostgreSQL mit pgvector, je Anwendung eigene DB“). Image `havora-db/postgres` aus `freehold-images` (offizielles `postgres:18-trixie` plus pgvector aus dem PGDG-Repo).

**Paketname ab 0.4.0 `havora-postgres`** (ADR 0030, Datenbanken als eigene Module): Das Modul heißt weiter `db` (Dienstnutzer `hv-db`, Datasets `db` und `db/data`, Abschnitt `db` der Antwortdatei, `requires: [db]` der Module, Units `havora-db-postgres`), damit Daten und Antwortdateien ohne Migration bleiben. `havora-db` ist nur noch ein Übergangspaket (hängt von `havora-postgres` und `havora-valkey` ab, siehe unten). Valkey (bis 0.3.0 hier) ist jetzt das Modul `valkey` aus `havora-valkey` (Repo `freehold-valkey`), MariaDB das Modul `mariadb` aus `havora-mariadb` (Repo `freehold-mariadb`).

Stand 0.4.0:
- PostgreSQL 18 läuft rootless im Container `havora-db-postgres` des Dienstnutzers `hv-db`, nur auf `127.0.0.1:5432`.
- Jedes Modul bekommt seine eigene Datenbank mit eigener Rolle und eigenem Passwort; fremde Datenbanken sind ihm verschlossen.
- Aktiv, sobald das Paket installiert ist (Basismodul), z. B. als Abhängigkeit von havora-chat.

## Was `havora apply` einrichtet

| Was | Wo |
|---|---|
| Home von `hv-db`: Umgebung, Liste der Datenbanken, Podman-Speicher | `<pool>/hv/db` → `/srv/hv/db` |
| Datenverzeichnis (`/var/lib/postgresql`, darin `18/docker`) | `<pool>/hv/db/data` (recordsize 16K, ohne 5-Minuten-Snapshots) |
| Passwort des Superusers `postgres` (Secret `postgres_admin`) | `/srv/hv/db/postgres.env` (0600) |
| Datenbanken aller aktiven Module mit Passwort (`databases`, havora-core ≥ 0.12.1) | `/srv/hv/db/accounts/databases` (0600) |
| Quadlet | `/etc/containers/systemd/users/<UID>/havora-db-postgres.container` |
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
- **Erweiterungen, z. B. pgvector** (ab 0.2.0, havora-core ≥ 0.13.0): `vector` ist im Image, aber nicht „trusted“: `CREATE EXTENSION vector` darf nur der Superuser. Ein Modul fordert sie an, havora-postgres legt sie als Superuser in dessen Datenbank an (`CREATE EXTENSION IF NOT EXISTS`, bei jedem Abgleich); die Rolle des Moduls bekommt keine Sonderrechte:

  ```yaml
  databases: [{name: rag, extensions: [vector]}]
  ```

  In der Liste steht sie als dritte Spalte (`rag <passwort> vector`). Eine Erweiterung, die das Image nicht kennt (`pg_available_extensions`), steht als `FEHLER Datenbank <name>: Erweiterung …` im Journal (`havora logs db-postgres`); die übrigen Datenbanken gehen trotzdem in Betrieb. Entfernt wird eine Erweiterung nie (Daten könnten daran hängen).

- **Laufzeitrolle** (ab 0.7.0, havora-core ≥ 0.140.0, Entscheidung Thorsten 2026-11-19 für havora-books): Anwendungen, die Eigentümer (Migrationen) und Laufzeit trennen können, setzen `runtime_account: true`:

  ```yaml
  databases: [{name: books, runtime_account: true}]
  ```

  Zusätzlich zur Eigentümerrolle `books` entsteht die Rolle `books_runtime` (Passwort `db_books_runtime`, Liste: `books <passwort> - books_runtime <passwort>`, `-` = keine Erweiterungen). Rechte: `LOGIN`, `NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT`; Mitgliedschaften in anderen Rollen entzieht jeder Abgleich; auf der Datenbank nur `CONNECT` (kein `TEMPORARY`), im Schema `public` (PostgreSQL ≥ 15) kein `CREATE`. Die Rolle besitzt nichts: Tabellen-, Sequenz- und Funktionsrechte vergibt die Anwendung nach ihrer Migration mit der Eigentümerrolle (Haben ≥ 0.10.0 macht das selbst). Damit kann die laufende Anwendung Schutz-Trigger weder löschen noch mit `ALTER TABLE … DISABLE TRIGGER` abschalten; `session_replication_role` darf sie ohnehin nicht setzen. Ohne Eintrag (Schalter entfernt, Modul aus) bekommt sie `NOLOGIN`, `release` löscht sie mit.

## Rotation und Entfernen (havora-core >= 0.50.0)

`module/bin/hooks` (Python, auf dem Host als root, psql per `podman exec` im Container; Passwörter nur über stdin):

- **`havora secret rotate postgres_admin`** (`rotate: hook`): `prepare` setzt das Passwort von `postgres` im laufenden PostgreSQL auf den neuen Wert (Anmeldung mit dem alten), `rollback` zurück (Anmeldung mit dem neuen, sonst dem alten). Danach rendert `apply` `postgres.env` neu und startet den Container neu. Die Passwörter `db_<name>` der Module rotieren ohne Hook: `scripts/accounts` setzt sie beim Neuladen.
- **`havora module purge <modul>`** (`hooks.release`): löscht je Datenbank des Moduls (engine postgres) Datenbank (`WITH (FORCE)`) und Rolle, aber nur Rollen mit dem Kennzeichen `havora`. Bis dahin hatte die Rolle nach dem Abschalten nur `NOLOGIN`.

## Umstieg von havora-db 0.3.0

- `apt upgrade` holt `havora-db` 0.4.0 (Übergangspaket), das `havora-postgres` (übernimmt die Dateien unter `/usr/share/havora/modules/db`, `Replaces`/`Breaks: havora-db (<< 0.4.0~)`) und `havora-valkey` nachzieht. PostgreSQL bleibt unverändert: gleiches Modul, gleicher Nutzer, gleiche Datasets und Units; `havora apply` sieht keine Änderung an der Datenbank.
- Das alte Valkey `havora-db-valkey` gehört nicht mehr zum Modul. Das Übergangspaket stoppt es beim Umstieg (`postinst`: `systemctl --user -M hv-db@ stop`, Quadlet entfernt), damit Port 6379 für `havora-valkey` frei ist, auch wenn `apply` das Modul `valkey` vor `db` einrichtet. Danach legt `havora apply` das neue Valkey an (Nutzer `hv-valkey`, Dataset `valkey`); die Passwörter `valkey_<modul>` und `valkey_admin` bleiben (zentraler Secret-Speicher), die Module merken nichts außer einem Neustart ihrer Verbindung.
- Die Daten des alten Valkey (Dataset `<pool>/hv/db/valkey`) werden **nicht** übernommen: Valkey ist Cache bzw. Broker. Verloren gehen höchstens Aufträge, die gerade in der Warteschlange standen; den Umstieg deshalb machen, wenn die Module nichts mehr abarbeiten (Paperless: Eingang leer, keine laufenden Aufgaben). Das Dataset bleibt liegen und kann nach dem Umstieg von Hand entfernt werden: `zfs destroy <pool>/hv/db/valkey`.
- Die Antwortdatei: `db.valkey_maxmemory` gibt es nicht mehr (`validate` meldet einen Fehler); der Wert heißt jetzt `valkey.maxmemory`.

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
```

## Sicherung

Replikation (bashclub-zsync), Update-Snapshots und die regelmäßigen Snapshots von `havora snapshot auto` (havora-core >= 0.40.0) erfassen `db/data` wie jedes Dataset, nur die 5-Minuten-Snapshots (`frequent`) nicht (`com.sun:auto-snapshot:frequent=false`): Eine Datenbank schreibt ständig, stündlich und seltener reicht. Ein Snapshot einer laufenden Datenbank ist absturzkonsistent (wie nach Stromausfall; PostgreSQL stellt per WAL wieder her), weil Daten und WAL im selben Dataset liegen und ein ZFS-Snapshot atomar ist; ein Snapshot-Hook (`pg_backup_start`) ist deshalb nicht nötig (ADR 0030). Logische Dumps je Datenbank sind offen.

## Bauen und testen

```
tests/run-in-container.sh          # Lint, pytest, Paketbau, lintian, Installationstest (SUITE=trixie)
```

E2E zusammen mit havora-chat (`freehold-chat/tests/vm`).

**E2E Datenbank-Module** (ADR 0030, `tests/vm/`): nur host, firewall, `db`, `valkey`, `mariadb` und ein Testmodul `dbtest` (Datenbank in PostgreSQL mit pgvector, in MariaDB, Valkey-Nutzer; keine Container). Zwei Modi: `MODE=frisch` (Neuinstallation) und `MODE=umstieg` (havora-db 0.3.0 aus havora-testing mit Daten, dann die gebauten Pakete: Daten und Passwörter bleiben, altes Valkey weg, neues läuft, Übergangspaket entfernbar). Gemeinsam: Units, Datasets, MariaDB nur mit eigener Datenbank, Valkey-Präfix, `havora status`, idempotent, Modul ab/an (Container weg, Daten bleiben), Neustart.

```
REF=origin/<branch> sh tests/vm/eingabe.sh <arbeitsbereich> <ziel>   # lokal; Arbeitsbereich mit freehold-core, -db, -valkey, -mariadb, -vm
sh tests/vm/push-images.sh                                           # Images vor der Veröffentlichung in die Test-Registry
# auf pvebuild, <ziel> dorthin kopiert:
IMAGES=override MODE=frisch  sh <ziel>/run-e2e.sh <ziel>             # Ergebnis <ziel>/ergebnis-frisch.txt
IMAGES=override MODE=umstieg sh <ziel>/run-e2e.sh <ziel>             # Ergebnis <ziel>/ergebnis-umstieg.txt
```

## Offen

- Logische Dumps (`pg_dump`) je Datenbank als Timer, Wiederherstellung einzelner Datenbanken.
- Hauptversion wechseln (pg_upgrade bzw. Dump/Restore) als geführter Ablauf.

Lizenz: AGPL-3.0-or-later.

## Zielgruppe und bestimmungsgemäße Verwendung

Havora Workspace ist eine Software für Unternehmen, Selbstständige und Organisationen (Unternehmer im Sinne von § 14 BGB). Sie ist dafür bestimmt, von fachkundigem Personal oder einem IT-Dienstleister auf einem eigenen Server installiert und betrieben zu werden, und ausschließlich für berufliche Zwecke gedacht. Ein Angebot an Verbraucher besteht nicht.

Der Quellcode in diesem Repository wird unentgeltlich unter der AGPL-3.0-or-later veröffentlicht, ohne Gewährleistung im Rahmen dieser Lizenz. Wer die Software aus diesem Repository selbst installiert und betreibt, tut das in eigener Verantwortung; Support, Updates und Betrieb sind nur Gegenstand eines gesonderten Vertrags mit Spille IT Solutions oder einem anderen Dienstleister.

Eine Haftung ist ausgeschlossen, soweit dies gesetzlich zulässig ist; die zwingende gesetzliche Haftung, insbesondere nach dem Produkthaftungsgesetz, bleibt unberührt.

### Sicherheitsregeln

Der Betrieb setzt voraus, dass der Betreiber diese Regeln einhält:

- Betrieb nur mit eingerichteter und regelmäßig geprüfter Datensicherung.
- Automatische Updates und Snapshots nicht abschalten.
- Dienste nur bewusst nach außen freigeben.

Einzelheiten stehen im Handbuch für Administratoren unter „Sicherheitskonzept“ (freehold-docs: `handbuch/admin/sicherheitskonzept.md`).

### Sicherheitslücken melden

Vermutete Sicherheitslücken bitte vertraulich an security@havora-it.de melden, nicht als öffentliches Ticket. Ablauf und unterstützte Versionen stehen in [SECURITY.md](SECURITY.md).

### Intended use

Havora Workspace is intended for businesses, self-employed professionals and organisations, for professional use only, installed and operated by qualified staff or an IT service provider. It is not offered to consumers. The source code is published free of charge under AGPL-3.0-or-later without warranty as set out in that licence; self-installation from this repository is at your own responsibility. Liability is excluded to the extent permitted by law; mandatory statutory liability, in particular under product liability law, remains unaffected.

Security rules for operators: run the server only with a configured and regularly tested backup; do not disable automatic updates and snapshots; expose services to the internet only deliberately. Details: administrator handbook, “Security concept” (freehold-docs: `handbuch/admin/sicherheitskonzept.md`).

Please report suspected vulnerabilities privately to security@havora-it.de, not as a public issue; see [SECURITY.md](SECURITY.md).

#!/bin/sh
# Prüfungen auf dem Testserver (als root) für tests/vm/run-e2e.sh: Zugänge
# des Testmoduls dbtest aus /etc/havora/dbtest/zugang.env, Clients in den
# Containern der Datenbank-Module.
# Aufruf: checks.sh <prüfung> [<wert>]
set -eu
# runuser in die Dienstnutzer: Arbeitsverzeichnis muss für sie lesbar sein
cd /
# shellcheck disable=SC1091
[ -r /etc/havora/dbtest/zugang.env ] && . /etc/havora/dbtest/zugang.env
as() {
	u=$1
	shift
	id=$(id -u "$u")
	runuser -u "$u" -- env XDG_RUNTIME_DIR="/run/user/$id" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$id/bus" "$@"
}
pg() { as hv-db podman exec -e PGPASSWORD="$PG_PASSWORD" havora-db-postgres psql -h 127.0.0.1 -U dbtest_pg -d dbtest_pg -qAtX -v ON_ERROR_STOP=1 -c "$1"; }
maria() { as hv-mariadb podman exec -e MYSQL_PWD="$MARIA_PASSWORD" havora-mariadb mariadb -h 127.0.0.1 -u dbtest_maria -N -B -e "$1"; }
# Valkey-Befehl als ein Argument, bewusst aufgeteilt
# shellcheck disable=SC2086
vk() { as "$1" podman exec "$2" env -u REDISCLI_AUTH valkey-cli -h 127.0.0.1 --user dbtest --pass "$VALKEY_PASSWORD" --no-auth-warning $3; }
active() { id -u "$1" >/dev/null && [ "$(systemctl --user -M "$1@" is-active "$2")" = active ]; }

case $1 in
units-neu)
	active hv-db havora-db-postgres.service && active hv-valkey havora-valkey.service && active hv-mariadb havora-mariadb.service || exit 1
	echo "OK havora-db-postgres, havora-valkey, havora-mariadb aktiv"
	;;
datasets)
	[ "$(zfs get -H -o value recordsize rpool/hv/db/data)" = 16K ]
	[ "$(zfs get -H -o value recordsize rpool/hv/mariadb/data)" = 16K ]
	zfs list rpool/hv/valkey/data >/dev/null
	[ "$(stat -c %U /srv/hv/valkey)" = hv-valkey ] && [ "$(stat -c %U /srv/hv/mariadb)" = hv-mariadb ] || exit 1
	echo "OK db/data und mariadb/data 16K, valkey/data, Eigentümer"
	;;
pg-write)
	pg "CREATE TABLE IF NOT EXISTS e2e (v text); INSERT INTO e2e VALUES ('$2')"
	;;
pg-read)
	[ "$(pg "SELECT count(*) FROM e2e WHERE v = '$2'")" = 1 ]
	echo "OK Zeile $2 in dbtest_pg"
	;;
pg-vector)
	v=$(pg "SELECT extversion FROM pg_extension WHERE extname = 'vector'")
	[ -n "$v" ] && echo "OK pgvector $v in dbtest_pg"
	;;
maria)
	[ "$MARIA_PORT" = 3306 ]
	maria "CREATE TABLE IF NOT EXISTS dbtest_maria.e2e (v VARCHAR(64)); INSERT INTO dbtest_maria.e2e VALUES ('$2');
CREATE TRIGGER IF NOT EXISTS dbtest_maria.keep BEFORE DELETE ON dbtest_maria.e2e FOR EACH ROW SIGNAL SQLSTATE '45000'"
	dbs=$(maria "SHOW DATABASES" | tr '\n' ' ')
	[ "$dbs" = "dbtest_maria information_schema " ] || [ "$dbs" = "information_schema dbtest_maria " ] || { echo "sichtbar: $dbs"; exit 1; }
	if maria "SELECT 1 FROM mysql.user LIMIT 1" 2>/dev/null; then echo "mysql.user lesbar"; exit 1; fi
	echo "OK MariaDB: Tabelle, Trigger, nur eigene Datenbank sichtbar"
	;;
maria-read)
	[ "$(maria "SELECT count(*) FROM dbtest_maria.e2e WHERE v = '$2'")" = 1 ]
	echo "OK Zeile $2 in dbtest_maria"
	;;
maria-locked)
	out=$(maria "SELECT 1" 2>&1 || true)
	echo "$out" | grep -q locked && echo "OK Nutzer dbtest_maria gesperrt"
	;;
parallel)
	# Alle drei Engines gleichzeitig: healthy, eigener Nutzer, Port nur auf
	# 127.0.0.1 und vom eigenen Nutzer, subuid-Bereiche und Datasets getrennt
	uids=""
	for e in "hv-db havora-db-postgres 5432 db" "hv-mariadb havora-mariadb 3306 mariadb" "hv-valkey havora-valkey 6379 valkey"; do
		# shellcheck disable=SC2086 # Felder bewusst aufteilen
		set -- $e
		h=$(as "$1" podman inspect -f '{{.State.Health.Status}}' "$2")
		[ "$h" = healthy ] || { echo "$2: $h"; exit 1; }
		uid=$(id -u "$1")
		uids="$uids $uid"
		l=$(ss -Hltne "sport = :$3")
		[ -n "$l" ] || { echo "Port $3 lauscht nicht"; exit 1; }
		echo "$l" | awk -v p="127.0.0.1:$3" -v u="uid:$uid" '$4 != p || index($0, u) == 0 { bad = 1 } END { exit bad }' ||
			{ echo "Port $3 nicht nur 127.0.0.1/$1:"; echo "$l"; exit 1; }
		[ "$(zfs get -H -o value mountpoint "rpool/hv/$4")" = "/srv/hv/$4" ]
		[ "$(stat -c %U "/srv/hv/$4")" = "$1" ] || { echo "/srv/hv/$4 gehört nicht $1"; exit 1; }
		grep -q "^$1:" /etc/subuid || { echo "kein subuid-Bereich für $1"; exit 1; }
	done
	# shellcheck disable=SC2086
	[ "$(echo $uids | tr ' ' '\n' | sort -u | wc -l)" = 3 ] || { echo "Nutzer nicht getrennt: $uids"; exit 1; }
	# subuid-Bereiche aller Nutzer überschneiden sich nicht
	sort -t: -k2,2n /etc/subuid | awk -F: 'NR > 1 && $2 < end { print "Überschneidung: " prev " / " $0; bad = 1 } { if ($2 + $3 > end) end = $2 + $3; prev = $0 } END { exit bad }'
	echo "OK postgres, mariadb, valkey parallel healthy; Nutzer$uids, Ports 5432/3306/6379 nur 127.0.0.1, subuid und Datasets getrennt"
	;;
valkey-neu)
	[ "$(vk hv-valkey havora-valkey "set dbtest:e2e $2")" = OK ]
	[ "$(vk hv-valkey havora-valkey "get dbtest:e2e")" = "$2" ]
	vk hv-valkey havora-valkey "get fremd:x" | grep -q NOPERM
	vk hv-valkey havora-valkey "flushall" | grep -q NOPERM
	echo "OK havora-valkey: Nutzer dbtest mit Präfix, FLUSHALL verboten"
	;;
valkey-alt)
	[ "$(vk hv-db havora-db-valkey "set dbtest:alt $2")" = OK ]
	echo "OK altes Valkey (havora-db 0.3.0) beschrieben"
	;;
valkey-alt-weg)
	! as hv-db podman container exists havora-db-valkey
	[ ! -e "/etc/containers/systemd/users/$(id -u hv-db)/havora-db-valkey.container" ]
	echo "OK altes Valkey gestoppt, Quadlet entfernt"
	;;
valkey-leer)
	[ -z "$(vk hv-valkey havora-valkey "get dbtest:alt")" ]
	echo "OK neues Valkey ohne alte Daten (Cache/Broker, dokumentiert)"
	;;
kein-container)
	! as "$2" podman container exists "$3"
	echo "OK $3 läuft nicht (keine Nutzer)"
	;;
status)
	havora status --checkmk >/tmp/status.txt || true
	for s in Datenbank Valkey MariaDB; do
		grep -E "^0 \"([^\"]* )?$s\"" /tmp/status.txt || { grep -E "$s" /tmp/status.txt; exit 1; }
	done
	;;
*)
	echo "unbekannte Prüfung $1" >&2
	exit 2
	;;
esac

#!/bin/sh
# Befehle für die Gegenseite werden bewusst lokal zusammengesetzt
# shellcheck disable=SC2029,SC2086,SC2317 # Hilfen laufen über check
# E2E Datenbank-Module (ADR 0030) auf dem Proxmox der Sandbox (als root dort):
# frische VM mit bashclub OS aus der ISO, nur host, firewall, db
# (havora-postgres), valkey, mariadb und das Testmodul dbtest.
#   MODE=frisch: Neuinstallation mit den gebauten Paketen; Datenbanken in
#     PostgreSQL (pgvector) und MariaDB, Valkey-Nutzer, Status, idempotent,
#     Modul ab- und wieder anschalten (Sperren, Container weg, Daten bleiben).
#   MODE=umstieg: zuerst havora-core und havora-db 0.3.0 aus havora-testing
#     mit dbtest 0.1 (PostgreSQL + Valkey), Daten schreiben; dann die
#     gebauten Pakete (havora-db wird Übergangspaket) und apply: Daten in
#     PostgreSQL und Passwörter bleiben, altes Valkey weg, neues läuft.
# Ergebnis: <eingabe>/ergebnis-<MODE>.txt (OK/FEHLER-Zeilen, Zusammenfassung).
# Danach VM löschen (--keep: behalten).
#
# Aufruf: run-e2e.sh <eingabe> [--keep]
#   <eingabe>: aus tests/vm/eingabe.sh
#   VMID, IP, MAC, PORT: Test-VM (Standard 9287, 10.91.0.187) und Port des
#     Antwortdatei-Servers; MEMORY: RAM der VM in MiB (Standard 8192)
#   IMAGES=override: Images aus der Test-Registry (push-images.sh, images.sh)
set -u
input=$(cd "$1" && pwd)
keep=${2:-}
mode=${MODE:-frisch}
vmid=${VMID:-9287}
ip=${IP:-10.91.0.187}
mac=${MAC:-52:54:00:91:01:87}
infra=10.91.0.20
havora_apt=${HAVORA_APT:-http://192.168.221.6:8080/pulp/content/havora/testing}
apt_proxy=${APT_PROXY:-http://10.91.0.20:3142}
failed=0
result=$input/ergebnis-$mode.txt
: >"$result"
ssh_opts="-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5"
sut() { timeout 900 ssh $ssh_opts "root@$ip" "cd /; $*"; }
sut_long() { timeout 3600 ssh $ssh_opts "root@$ip" "cd /; $*"; }
infra() { timeout 300 ssh $ssh_opts "debian@$infra" "$@"; }
check() {
	name=$1
	shift
	if "$@" >/tmp/e2e-dbsplit-check.txt 2>&1; then
		echo "OK     $name" | tee -a "$result"
	else
		echo "FEHLER $name" | tee -a "$result"
		tail -15 /tmp/e2e-dbsplit-check.txt | sed 's/^/       /' | tee -a "$result"
		failed=$((failed + 1))
	fi
}
c() { sut "sh /root/e2e/checks.sh $*"; }
apply() { sut_long "havora apply" >/tmp/e2e-dbsplit-apply.txt 2>&1 || { tail -20 /tmp/e2e-dbsplit-apply.txt; return 1; }; }
idempotent() { sut "havora apply -n | grep -qx 'Keine Änderungen.'"; }
wait_sut() {
	sleep 15
	for _ in $(seq 60); do sut true 2>/dev/null && return 0; sleep 5; done
	return 1
}
finish() {
	echo "== Ergebnis $mode: $failed Fehler" | tee -a "$result"
	if [ "$keep" != --keep ]; then
		qm stop "$vmid" >/dev/null 2>&1
		qm destroy "$vmid" --purge >/dev/null 2>&1
	fi
	[ "$failed" -eq 0 ]
	exit $?
}

echo "== VM $vmid ($ip) mit bashclub OS, Modus $mode" | tee -a "$result"
MEMORY=${MEMORY:-8192} DISK=40 PORT=${PORT:-8187} sh "$input/bashclub-os-sut.sh" "$vmid" "$ip" "$mac" ||
	{ echo "FEHLER Installation gescheitert" | tee -a "$result"; failed=1; finish; }
wait_sut || { echo "FEHLER Testserver nicht erreichbar" | tee -a "$result"; failed=1; finish; }
thp=$(infra "sudo tang-show-keys" | head -1)
disk=$(sut "ls /dev/disk/by-id/ | grep -m1 'drive-scsi1$'")
sut "mkdir -p /root/e2e"
scp $ssh_opts -qr "$input"/* "root@$ip:/root/e2e/"
sut "cat /root/e2e/staende.txt" | sed 's/^/       Stand: /' | tee -a "$result"
check "Installer-Ersatz (rpool/hv, Tang, Test-Registry)" sut "sh /root/e2e/sut-prepare.sh /dev/disk/by-id/$disk http://$infra $thp $infra"
check "Paketquellen: havora-testing" sut "APT_PROXY=$apt_proxy sh /root/e2e/quelle.sh $havora_apt"
# Antwortdatei am Standardort (havora apply ohne -c)
sut "umask 077 && sed 's/__TANG_THP__/$thp/' /root/e2e/havora.yaml >/var/lib/havora/havora.yaml"
# DNS-Zugang nur für validate (ohne havora-proxy ungenutzt)
sut "mkdir -p /var/lib/havora && umask 077 && printf 'e2e_tsig: \"hmac-sha256:e2e:c2VjcmV0\"\\n' >/var/lib/havora/secrets.yaml"
install="DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 install -qq -y"
[ "$failed" -eq 0 ] || finish

if [ "$mode" = umstieg ]; then
	echo "== Stand vorher: havora-db 0.3.0 aus havora-testing" | tee -a "$result"
	check "Pakete alt (havora-core, havora-db 0.3.0 aus testing, dbtest 0.1)" sut_long "$install havora-host havora-firewall havora-core havora-db=0.3.0 /root/e2e/alt/havora-dbtest_0.1_all.deb"
	# Test-Images erst nach havora-host (bringt policy.json mit)
	check "Test-Images (${IMAGES:-veröffentlicht})" sut "sh /root/e2e/images.sh ${IMAGES:-}"
	sut "dpkg-query -W 'havora-*'" | sed 's/^/       Stand: /' | tee -a "$result"
	check "apply (alt)" apply
	check "Daten schreiben: PostgreSQL" c pg-write vorher-1
	check "Daten schreiben: altes Valkey" c valkey-alt alt-1
	sut "cp /var/lib/havora/secrets/db_dbtest_pg /var/lib/havora/secrets/valkey_dbtest /root/" 2>/dev/null
	echo "== Umstieg: gebaute Pakete" | tee -a "$result"
	check "apt install der gebauten Pakete (havora-db wird Übergangspaket, dbtest 0.2)" sut_long "$install /root/e2e/neu/*.deb"
	check "Übergangspaket hat altes Valkey gestoppt (vor apply)" c valkey-alt-weg
	check "havora validate ohne FEHLER" sh -c "ssh $ssh_opts root@$ip 'havora validate' 2>&1 | grep -q '^OK'"
	check "apply (neu)" apply
	check "Daten in PostgreSQL erhalten" c pg-read vorher-1
	check "Passwörter unverändert (db_dbtest_pg, valkey_dbtest)" sut "cmp /root/db_dbtest_pg /var/lib/havora/secrets/db_dbtest_pg && cmp /root/valkey_dbtest /var/lib/havora/secrets/valkey_dbtest"
	check "neues Valkey ohne alte Daten" c valkey-leer
	check "altes Dataset db/valkey bleibt liegen" sut "zfs list rpool/hv/db/valkey"
	check "Übergangspaket entfernbar, havora-postgres bleibt" sut "DEBIAN_FRONTEND=noninteractive apt-get remove -qq -y havora-db && dpkg-query -W havora-postgres && test -f /usr/share/havora/modules/db/module.yaml"
else
	echo "== Neuinstallation" | tee -a "$result"
	# ohne das Übergangspaket havora-db
	check "Pakete (gebaute, dbtest 0.2)" sut_long "$install havora-host havora-firewall \$(ls /root/e2e/neu/*.deb | grep -v '/havora-db_')"
	# Test-Images erst nach havora-host (bringt policy.json mit)
	check "Test-Images (${IMAGES:-veröffentlicht})" sut "sh /root/e2e/images.sh ${IMAGES:-}"
	sut "dpkg-query -W 'havora-*'" | sed 's/^/       Stand: /' | tee -a "$result"
	check "havora validate ohne FEHLER" sh -c "ssh $ssh_opts root@$ip 'havora validate' 2>&1 | grep -q '^OK'"
	check "apply" apply
	check "PostgreSQL schreiben" c pg-write frisch-1
fi

echo "== Gemeinsame Prüfungen" | tee -a "$result"
check "Units der drei Module aktiv" c units-neu
check "Drei Engines parallel: healthy, Nutzer, Ports, subuid, Datasets getrennt" c parallel
check "Datasets und recordsize" c datasets
check "pgvector in dbtest_pg" c pg-vector
check "MariaDB: Tabelle, Trigger, nur eigene Datenbank" c maria m-1
check "Valkey: Nutzer dbtest mit Präfix" c valkey-neu v-1
check "havora status: Datenbank, Valkey, MariaDB OK" c status
check "apply idempotent" idempotent
check "Modul dbtest abschalten" sut_long "havora module disable dbtest"
check "ohne Nutzer: Container havora-mariadb und havora-valkey weg" sh -c "ssh $ssh_opts root@$ip 'sh /root/e2e/checks.sh kein-container hv-mariadb havora-mariadb' && ssh $ssh_opts root@$ip 'sh /root/e2e/checks.sh kein-container hv-valkey havora-valkey'"
check "Modul dbtest wieder an" sut_long "havora module enable dbtest"
check "MariaDB-Daten nach Wiedereinschalten da" c maria-read m-1
check "PostgreSQL-Daten da" c pg-read "$([ "$mode" = umstieg ] && echo vorher-1 || echo frisch-1)"
check "Neustart des Servers, danach alle drei aktiv und healthy" sh -c "ssh $ssh_opts root@$ip 'systemctl reboot' ; sleep 20; for i in \$(seq 90); do ssh $ssh_opts root@$ip 'sh /root/e2e/checks.sh units-neu && sh /root/e2e/checks.sh parallel' 2>/dev/null && exit 0; sleep 10; done; ssh $ssh_opts root@$ip sh /root/e2e/checks.sh parallel; exit 1"
check "nach Neustart: Login PostgreSQL" c pg-read "$([ "$mode" = umstieg ] && echo vorher-1 || echo frisch-1)"
check "nach Neustart: Login MariaDB" c maria-read m-1
check "nach Neustart: Valkey mit Modulnutzer" c valkey-neu v-2
finish

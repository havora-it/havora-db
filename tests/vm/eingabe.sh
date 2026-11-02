#!/bin/sh
# Eingabe für tests/vm/run-e2e.sh zusammenstellen (lokal, mit podman):
# havora-core, havora-postgres + havora-db (Übergang), havora-valkey und
# havora-mariadb aus den Repos bauen (debian:trixie), dazu das Testmodul
# havora-dbtest in zwei Fassungen (alt: vor ADR 0030, neu: mit MariaDB) und
# die Testdateien aus freehold-vm. Alles andere (havora-host, -firewall, für
# den Umstieg havora-core und havora-db 0.3.0) kommt aus havora-testing.
#
# Aufruf: eingabe.sh <arbeitsbereich> <ziel>
#   <arbeitsbereich>: Verzeichnis mit freehold-core, -db, -valkey, -mariadb
#     und -vm (Git-Repos)
#   REF (Standard origin/main): Stand der Pakete und von freehold-vm;
#     REF_CORE, REF_DB, REF_VALKEY, REF_MARIADB übersteuern je Repo
set -eu
ws=$(cd "$1" && pwd)
mkdir -p "$2/neu" "$2/alt"
out=$(cd "$2" && pwd)
here=$(cd "$(dirname "$0")" && pwd)
ref=${REF:-origin/main}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
rm -f "$out"/neu/*.deb "$out"/alt/*.deb "$out/staende.txt"

build() {
	mkdir -p "$work/src-$1" "$work/out-$1"
	git -C "$ws/freehold-$1" archive "$2" | tar -x -C "$work/src-$1"
	podman run --rm --security-opt label=disable -v "$work/src-$1:/src:ro" -v "$work/out-$1:/out" \
		docker.io/library/debian:trixie sh -c '
		set -e
		apt-get update -qq >/dev/null
		DEBIAN_FRONTEND=noninteractive apt-get install -qq -y --no-install-recommends build-essential debhelper fakeroot dh-python python3 python3-jinja2 python3-jsonschema python3-yaml >/dev/null
		cp -a /src /b && cd /b && dpkg-buildpackage -us -uc -b >/tmp/bau.log 2>&1 || { tail -20 /tmp/bau.log; exit 1; }; cp ../*.deb /out/'
	cp "$work/out-$1"/*.deb "$out/neu/"
	echo "freehold-$1 $(git -C "$ws/freehold-$1" rev-parse --short "$2") (Paket gebaut)" >>"$out/staende.txt"
}
for b in core db valkey mariadb; do
	r=$(echo "REF_$b" | tr '[:lower:]' '[:upper:]')
	eval "rb=\${$r:-$ref}"
	# shellcheck disable=SC2154 # per eval gesetzt
	build "$b" "$rb"
done

# Testmodul: nur module.yaml und ein Template, ohne debhelper
dbtest() {
	d=$work/dbtest-$1
	mkdir -p "$d/DEBIAN" "$d/usr/share/havora/modules/dbtest/templates"
	cp "$here/dbtest/$1/module.yaml" "$d/usr/share/havora/modules/dbtest/"
	cp "$here/dbtest/$1/zugang.j2" "$d/usr/share/havora/modules/dbtest/templates/"
	printf 'Package: havora-dbtest\nVersion: %s\nArchitecture: all\nMaintainer: Test <test@example.org>\nDepends: %s\nDescription: Nur E2E: Testmodul Datenbanken\n' "$2" "$3" >"$d/DEBIAN/control"
	# dpkg-deb im Container (auch auf Rechnern ohne dpkg)
	podman run --rm --security-opt label=disable -v "$d:/pkg:ro" -v "$out/$1:/out" docker.io/library/debian:trixie \
		dpkg-deb --root-owner-group -b /pkg "/out/havora-dbtest_$2_all.deb" >/dev/null
}
dbtest alt 0.1 "havora-core (>= 0.22.0), havora-db (>= 0.3.0)"
dbtest neu 0.2 "havora-core (>= 0.30.0), havora-postgres (>= 0.4.0), havora-mariadb, havora-valkey"

for f in proxmox/sut-prepare.sh proxmox/bashclub-os-sut.sh proxmox/full/quelle.sh; do
	git -C "$ws/freehold-vm" show "$ref:$f" >"$out/$(basename "$f")" 2>/dev/null ||
		git -C "$ws/freehold-vm" show "origin/main:$f" >"$out/$(basename "$f")"
done
echo "freehold-vm $(git -C "$ws/freehold-vm" rev-parse --short origin/main) (Testdateien)" >>"$out/staende.txt"
cp "$here/havora.yaml" "$here/checks.sh" "$here/images.sh" "$here/run-e2e.sh" "$out/"
ls "$out" "$out/neu" "$out/alt"
cat "$out/staende.txt"

#!/bin/sh
# Lint, Tests, Paketbau und Installationstest in Debian (als root, verändert
# das System: nur in einem Wegwerf-Container). Aufruf aus
# tests/run-in-container.sh (podman) oder direkt im CI-Container.
# $1: Quellverzeichnis (Standard: dieses Repo)
set -eu
src=$(cd "${1:-$(dirname "$0")/..}" && pwd)
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -qq -y --no-install-recommends \
	build-essential shellcheck pyflakes3 gitleaks python3-pytest python3-jinja2 python3-jsonschema \
	python3-yaml debhelper devscripts lintian fakeroot >/dev/null
cp -a "$src" /build && cd /build
sh tests/lint.sh
python3 -m pytest -q -p no:cacheprovider tests
dpkg-buildpackage -us -uc -b >/dev/null
lintian --fail-on error,warning ../havora-postgres_*.deb ../havora-db_*.deb
# Platzhalter für havora-core und havora-host (eigene Repos), podman (der
# Installationstest startet keinen Container) und havora-valkey (eigenes
# Repo). Version ist die Mindestversion aus debian/control
for p in havora-core havora-host podman havora-valkey; do
	v=$(sed -n "s/.*$p (>= \([^)]*\)).*/\1/p" debian/control | head -n1)
	mkdir -p /tmp/$p/DEBIAN
	printf "Package: %s\nVersion: %s\nArchitecture: all\nMaintainer: Test <test@example.org>\nDescription: Platzhalter\n" $p "${v:-0.0.0}" > /tmp/$p/DEBIAN/control
	dpkg-deb -b /tmp/$p /tmp/$p.deb >/dev/null
done
DEBIAN_FRONTEND=noninteractive apt-get install -qq -y /tmp/havora-core.deb /tmp/havora-host.deb /tmp/podman.deb /tmp/havora-valkey.deb >/dev/null
# Umstieg: havora-db 0.3.0 (Platzhalter mit einer Datei des Moduls) wird zum
# Übergangspaket, havora-postgres übernimmt die Dateien (Replaces/Breaks)
mkdir -p /tmp/old/DEBIAN /tmp/old/usr/share/havora/modules/db
printf "Package: havora-db\nVersion: 0.3.0\nArchitecture: all\nMaintainer: Test <test@example.org>\nDescription: alt\n" > /tmp/old/DEBIAN/control
echo "name: db" > /tmp/old/usr/share/havora/modules/db/module.yaml
dpkg-deb -b /tmp/old /tmp/havora-db-alt.deb >/dev/null
DEBIAN_FRONTEND=noninteractive apt-get install -qq -y /tmp/havora-db-alt.deb >/dev/null
DEBIAN_FRONTEND=noninteractive apt-get install -qq -y ../havora-postgres_*.deb ../havora-db_*.deb >/dev/null
test "$(dpkg-query -S /usr/share/havora/modules/db/module.yaml)" = "havora-postgres: /usr/share/havora/modules/db/module.yaml"
grep -q "package: havora-postgres" /usr/share/havora/modules/db/module.yaml
for f in module.yaml schema.json bin/status scripts/accounts quadlet/havora-db-postgres.container \
	templates/postgres.env.j2 templates/databases.j2; do
	test -f "/usr/share/havora/modules/db/$f"
done
test ! -e /usr/share/havora/modules/db/quadlet/havora-db-valkey.container
test -x /usr/share/havora/modules/db/bin/status
test -x /usr/share/havora/modules/db/bin/busy-transactions
test -x /usr/share/havora/modules/db/scripts/accounts
# Übergangspaket lässt sich entfernen, havora-postgres bleibt
DEBIAN_FRONTEND=noninteractive apt-get remove -qq -y havora-db >/dev/null
test -f /usr/share/havora/modules/db/module.yaml
echo "Installationstest OK"

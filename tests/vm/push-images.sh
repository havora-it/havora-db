#!/bin/sh
# Nur E2E: Images (gleiche Digests wie images.yaml in freehold-images)
# unsigniert in die Test-Registry unter dbsplit-e2e/… (vor der
# Veröffentlichung durch freehold-images). Auf einem Rechner mit skopeo und
# Zugang zur Test-Registry (Infra-VM, Standard 192.168.200.20).
set -eu
r=${REGISTRY:-192.168.200.20}
o="--dest-tls-verify=false --retry-times 3 --override-arch amd64 --override-os linux"
valkey=docker://docker.io/valkey/valkey@sha256:3ab0eca823ebbf0fe352476ebac330ac9e5f14b592b9a954eab296d341e81b0e
mariadb=docker://docker.io/library/mariadb@sha256:c4124d1afa875e47f2892edf26b482fa54f796e2f342d3717a04ca091a22a9bd
# shellcheck disable=SC2086 # Optionen
skopeo copy -q $o "$valkey" "docker://$r/dbsplit-e2e/havora-db/valkey:9.1"
# shellcheck disable=SC2086
skopeo copy -q $o "$valkey" "docker://$r/dbsplit-e2e/havora-valkey/valkey:9.1"
# shellcheck disable=SC2086
skopeo copy -q $o "$mariadb" "docker://$r/dbsplit-e2e/havora-mariadb/mariadb:11.8"
echo "Images unter $r/dbsplit-e2e/ bereit"

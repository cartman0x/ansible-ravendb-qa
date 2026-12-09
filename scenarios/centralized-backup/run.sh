#!/usr/bin/env bash
# scenarios/centralized-backup/run.sh -- teardown + 1-node lab + one centralized-backup test.
# scenarios/backup_history/run.sh is a link to it: the suite is the folder it is called from.
# Usage: run.sh <test> <rdb_version | path-or-url to .deb> [-e foo=bar ...]
#   <test>  a folder next to this script, e.g. one_backup_per_slot; runs <test>/<test>.yml
#   e.g.  run.sh one_backup_per_slot 7.2.8
#         run.sh 5_minute_holdback builds/raven-pr12345.deb
# Certs come from $CERT_DIR and the domain from $RAVENDB_DOMAIN (inventory/group_vars/all.yml).
# Every -e is passed to every step (lab and scenario).  NODES=3 builds a 3-node cluster (default 1).
set -euo pipefail

TEST="${1:-}"; BUILD="${2:-}"
[ -n "$TEST" ] && [ -n "$BUILD" ] && [[ "$TEST" != -* ]] && [[ "$BUILD" != -* ]] \
  || { echo "Usage: $0 <test> <rdb_version | .deb path or URL> [-e foo=bar ...]"; exit 2; }
shift 2
EXTRA=("$@")

SUITE="$(basename "$(cd "$(dirname "$0")" && pwd)")"
cd "$(dirname "$0")/../.."
PLAYBOOK="scenarios/$SUITE/$TEST/$TEST.yml"
[ -f "$PLAYBOOK" ] || { echo "ERROR: no test '$TEST' ($PLAYBOOK not found)"; exit 2; }

if [[ "$BUILD" =~ ^https?:// ]] || [[ "$BUILD" == *.deb ]]; then
  if [[ ! "$BUILD" =~ ^https?:// ]]; then
    [[ "$BUILD" = /* ]] || BUILD="$PWD/$BUILD"
    [ -f "$BUILD" ] || { echo "ERROR: $BUILD not found"; exit 3; }
  fi
  INSTALL=( -e custom_build="$BUILD" --skip-tags download )
else
  INSTALL=( -e rdb_version="$BUILD" )
fi

# sudo: -k so a password cached in this terminal doesn't count as passwordless.
if sudo -k -n true 2>/dev/null; then
  export ANSIBLE_BECOME_PASS="${ANSIBLE_BECOME_PASS:-unused}"
else
  if [ -z "${ANSIBLE_BECOME_PASS:-}" ]; then
    IFS= read -rsp "BECOME password: " ANSIBLE_BECOME_PASS; echo
    export ANSIBLE_BECOME_PASS
  fi
  printf '%s\n' "$ANSIBLE_BECOME_PASS" | sudo -S -k -p '' -v 2>/dev/null || { echo "ERROR: sudo rejected the BECOME password"; exit 4; }
fi

NODES="${NODES:-1}"
C=( -e clusters_count=1 -e nodes_per_cluster="$NODES" "${EXTRA[@]}" )
MEM=(); [ -n "${CONTAINER_MEMORY:-}" ] && MEM=( -e container_memory="$CONTAINER_MEMORY" )

step() { printf '\n\033[1;36m[%s] %s\033[0m\n' "$(date +%H:%M:%S)" "$*"; }

echo "$SUITE/$TEST  lab=1x$NODES  build=$BUILD"

step "teardown";  ansible-playbook playbooks/teardown_containers.yml "${C[@]}"
step "provision"; ansible-playbook playbooks/provision_nodes.yml     "${C[@]}" "${MEM[@]}"
step "install";   ansible-playbook playbooks/install_ravendb.yml     "${C[@]}" "${INSTALL[@]}"
step "form";      ansible-playbook playbooks/form_clusters.yml       "${C[@]}"
step "$TEST";     ansible-playbook "$PLAYBOOK"                        "${EXTRA[@]}"

step "$TEST: done"

#!/usr/bin/env bash
# scenarios/company-1/RKC14/run.sh -- teardown + 1-node lab on 5.4 + seed54.yml + upgrade to 6.2
# + rkc14.yml.
# Usage: run.sh <v62_version> <v_new> [-e foo=bar ...]
#   <v62_version>  6.2 version the database passes through, e.g. 6.2.20
#   <v_new>        the .deb under test, e.g. builds/raven-pr12345.deb
#   RKC14_V54      5.4 version the database is created on (default 5.4.214, the newest built for
#                  the lab's Ubuntu 22.04)
#
# a database created on 5.4, upgraded to 6.2, then to the build under test
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1  # CPython 3.12.0-3.12.3 marshal bug

# Pull positionals up to the first -flag; everything from there on is forwarded -e overrides.
POS=()
while [ $# -gt 0 ]; do case "$1" in -*) break;; *) POS+=("$1"); shift;; esac; done
EXTRA=("$@")

V62="${POS[0]:-}"; V_NEW="${POS[1]:-}"; V54="${RKC14_V54:-5.4.214}"
[ -n "$V62" ] && [ -n "$V_NEW" ] || { echo "Usage: $0 <v62_version e.g. 6.2.20> <v_new> [-e foo=bar ...]  (RKC14_V54=5.4.N to pick the 5.4)"; exit 2; }
[[ "$V62" =~ ^6\.2\.[0-9]+$ ]] || { echo "ERROR: v62_version must look like 6.2.N (got '$V62')"; exit 2; }
[[ "$V54" =~ ^5\.4\.[0-9]+$ ]] || { echo "ERROR: RKC14_V54 must look like 5.4.N (got '$V54')"; exit 2; }

cd "$(dirname "$0")/../../.."
. scenarios/company-1/rkc-common/crash_check.sh   # on exit: did RavenDB crash? (OOM, restart, serious exception)
[[ "$V_NEW" = /* ]] || V_NEW="$PWD/$V_NEW"
[ -f "$V_NEW" ] || { echo "ERROR: $V_NEW not found"; exit 3; }
NEW_ARGS=( -e @scenarios/company-1/rkc-common/lab.yml -e custom_build="$V_NEW" --skip-tags download )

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

C=( -e @scenarios/company-1/rkc-common/lab.yml -e clusters_count=1 -e nodes_per_cluster=1 )
MEM=(); [ -n "${CONTAINER_MEMORY:-}" ] && MEM=( -e container_memory="$CONTAINER_MEMORY" )   # e.g. CONTAINER_MEMORY=10g run.sh ...

step() { printf '\n\033[1;36m[%s] %s\033[0m\n' "$(date +%H:%M:%S)" "$*"; }

echo "RKC-14  lab=1x1  $V54 -> $V62 -> $V_NEW"

step "teardown";       ansible-playbook playbooks/teardown_containers.yml "${C[@]}"
step "provision";      ansible-playbook playbooks/provision_nodes.yml     "${C[@]}" "${MEM[@]}"
step "install $V54";   ansible-playbook playbooks/install_ravendb.yml     "${C[@]}" -e rdb_version="$V54"
step "form";           ansible-playbook playbooks/form_clusters.yml       "${C[@]}"
step "seed on 5.4";    ansible-playbook scenarios/company-1/RKC14/seed54.yml "${C[@]}" -e rkc14_v54_version="$V54" "${EXTRA[@]}"
step "upgrade to $V62"; ansible-playbook toolbox/service/upgrade_node.yml "${C[@]}" -e target=1a -e rdb_version="$V62"
step "rkc14";          ansible-playbook scenarios/company-1/RKC14/rkc14.yml \
                           "${NEW_ARGS[@]}" -e rkc_v62_version="$V62" -e rkc14_v54_version="$V54" "${EXTRA[@]}"

step "RKC-14 done"

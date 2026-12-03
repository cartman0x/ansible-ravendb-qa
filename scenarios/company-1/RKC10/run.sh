#!/usr/bin/env bash
# scenarios/company-1/RKC10/run.sh -- teardown + 1-node lab on 6.2 + ../RKC5/rkc5.yml with RKC10/vars.yml.
# Usage: run.sh <v62_version> <v_new> [-e foo=bar ...]
#   <v62_version>  6.2 version the lab starts on, e.g. 6.2.20
#   <v_new>        the .deb under test, e.g. builds/raven-pr12345.deb
#
# RKC5 (several databases cleaning up at once, measured) on databases that do NOT fit in memory:
# ~12 GB of data (3 dbs) in a container capped at RKC10_MEMORY (default 8g), on a disk capped like a
# cloud volume (AWS gp3 baseline: 3000 IOPS, 125 MB/s -- rkc5_io_iops / rkc5_io_mbps).  See RKC10/vars.yml.
#   RKC10_MEMORY=6g scenarios/company-1/RKC10/run.sh 6.2.20 builds/raven-prNNN.deb   # tighter
#
# WARNING: the first step tears down the lab (every container). Do not run it while another
# test uses the lab.
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1  # CPython 3.12.0-3.12.3 marshal bug

# Pull positionals up to the first -flag; everything from there on is forwarded -e overrides.
POS=()
while [ $# -gt 0 ]; do case "$1" in -*) break;; *) POS+=("$1"); shift;; esac; done
EXTRA=("$@")

V62="${POS[0]:-}"; V_NEW="${POS[1]:-}"
[ -n "$V62" ] && [ -n "$V_NEW" ] || { echo "Usage: $0 <v62_version e.g. 6.2.20> <v_new> [-e foo=bar ...]"; exit 2; }
[[ "$V62" =~ ^6\.2\.[0-9]+$ ]] || { echo "ERROR: v62_version must look like 6.2.N (got '$V62')"; exit 2; }

cd "$(dirname "$0")/../../.."
. scenarios/company-1/rkc-common/crash_check.sh   # on exit: did RavenDB crash? (OOM, restart, serious exception)
[[ "$V_NEW" = /* ]] || V_NEW="$PWD/$V_NEW"
[ -f "$V_NEW" ] || { echo "ERROR: $V_NEW not found"; exit 3; }
NEW_ARGS=( -e @scenarios/company-1/rkc-common/lab.yml -e custom_build="$V_NEW" --skip-tags download )

# sudo -k: ignore a cached password, so -n passes only when sudo truly needs none.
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
# The point of RKC10: the container gets LESS memory than the data.  Its own variable, so the
# CONTAINER_MEMORY that remote.sh / run_all set for the other tests (90% of RAM) does not apply.
CONTAINER_MEMORY="${RKC10_MEMORY:-8g}"
MEM=(); [ -n "${CONTAINER_MEMORY:-}" ] && MEM=( -e container_memory="$CONTAINER_MEMORY" )

step() { printf '\n\033[1;36m[%s] %s\033[0m\n' "$(date +%H:%M:%S)" "$*"; }

echo "RKC-10  lab=1x1  from=$V62  to=$V_NEW"

step "teardown";  ansible-playbook playbooks/teardown_containers.yml "${C[@]}"
step "provision"; ansible-playbook playbooks/provision_nodes.yml     "${C[@]}" "${MEM[@]}"
step "install";   ansible-playbook playbooks/install_ravendb.yml     "${C[@]}" -e rdb_version="$V62"
step "form";      ansible-playbook playbooks/form_clusters.yml       "${C[@]}"
step "rkc10 (RKC5 playbook, data > memory)"; ansible-playbook scenarios/company-1/RKC5/rkc5.yml -e @scenarios/company-1/RKC10/vars.yml \
                      "${NEW_ARGS[@]}" -e rkc_v62_version="$V62" "${EXTRA[@]}"

step "RKC-10 done"

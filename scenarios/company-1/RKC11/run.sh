#!/usr/bin/env bash
# scenarios/company-1/RKC11/run.sh -- teardown (need to think how to remove teardown and instead run all tests one after another) + 3-node cluster (1a, 1b, 1c) on 6.2 + rkc11.yml.
#
# Usage: run.sh <v62_version> <v_new>
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1  # CPython 3.12.0-3.12.3 marshal bug
# Time every task: a clock line under each TASK header, and the 40 slowest tasks at the end of each play.
export ANSIBLE_CALLBACKS_ENABLED=ansible.posix.profile_tasks PROFILE_TASKS_TASK_OUTPUT_LIMIT=40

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

if sudo -k -n true 2>/dev/null; then
  export ANSIBLE_BECOME_PASS="${ANSIBLE_BECOME_PASS:-unused}"
else
  if [ -z "${ANSIBLE_BECOME_PASS:-}" ]; then
    IFS= read -rsp "BECOME password: " ANSIBLE_BECOME_PASS; echo
    export ANSIBLE_BECOME_PASS
  fi
  printf '%s\n' "$ANSIBLE_BECOME_PASS" | sudo -S -k -p '' -v 2>/dev/null || { echo "ERROR: sudo rejected the BECOME password"; exit 4; }
fi

C=( -e @scenarios/company-1/rkc-common/lab.yml -e clusters_count=1 -e nodes_per_cluster=3 )
MEM=(); [ -n "${CONTAINER_MEMORY:-}" ] && MEM=( -e container_memory="$CONTAINER_MEMORY" )

step() { printf '\n\033[1;36m[%s] %s\033[0m\n' "$(date +%H:%M:%S)" "$*"; }

echo "RKC-11  lab=1x3 (1c slow)  from=$V62  to=$V_NEW"

# A run that failed before step 4 leaves 1c's disk cap (rkc-common/io_cap.yml) in place; stopping a
# container that slow takes minutes.  Even uncapped, a node that just wrote a lot can take over the
# teardown's 60s docker-API timeout to stop.  So: lift every cap, then stop the lab here (docker stop
# waits as long as it takes) -- the teardown then only removes stopped containers.
step "lift leftover disk caps, stop the lab"
for n in 1a 1b 1c; do
  id=$(docker inspect -f '{{.Id}}' "$n" 2>/dev/null) || continue
  cg=/sys/fs/cgroup/system.slice/docker-$id.scope; [ -d "$cg" ] || cg=/sys/fs/cgroup/docker/$id
  [ -f "$cg/io.max" ] || continue          # (cgroup files report size 0 -- test -f, not -s)
  sudo cat "$cg/io.max" | while read -r mm _; do
    echo "$mm riops=max wiops=max rbps=max wbps=max" | sudo tee "$cg/io.max" >/dev/null && echo "$n: lifted cap on $mm"
  done
done
running=$(docker ps --format '{{.Names}}' | grep -xE '1a|1b|1c' || true)
[ -z "$running" ] || { echo "stopping:" $running; time docker stop -t 30 $running >/dev/null; }

step "teardown";  ansible-playbook playbooks/teardown_containers.yml "${C[@]}"
step "provision"; ansible-playbook playbooks/provision_nodes.yml     "${C[@]}" "${MEM[@]}"
step "install";   ansible-playbook playbooks/install_ravendb.yml     "${C[@]}" -e rdb_version="$V62"
step "form";      ansible-playbook playbooks/form_clusters.yml       "${C[@]}"
step "rkc11";     ansible-playbook scenarios/company-1/RKC11/rkc11.yml "${NEW_ARGS[@]}" -e rkc_v62_version="$V62" "${EXTRA[@]}"

step "RKC-11 done"
# scenarios/company-1/rkc-common/crash_check.sh -- sourced by every RKC run.sh, after its `cd` to the
# repo root.  When run.sh exits -- passed or failed -- it runs crash_check.py on the lab: RavenDB
# killed for memory, restarted by systemd after dying, or a serious exception in its logs.
# A test that passed but crashed exits 5; a failed test keeps its own exit code.
#   RKC_ALLOW_RESTARTS=N   restarts the test causes on purpose (RKC6 kills RavenDB)
#   RKC_CRASH_EXPECT=RE    log lines the test causes on purpose (RKC9 fills the disk) -- not serious
#   RKC_CRASH_CHECK=0      skip the check

_rkc_crash_check() {
  local rc=$? net
  trap - EXIT
  if [ "${RKC_CRASH_CHECK:-1}" != 0 ]; then
    net=$(sed -n 's/^docker_network_name: *//p' inventory/group_vars/all.yml 2>/dev/null)
    printf '\n\033[1;36m[%s] crash check\033[0m\n' "$(date +%H:%M:%S)"
    python3 scenarios/company-1/rkc-common/crash_check.py --network "${net:-ravendb-qa}" \
        --allow-restarts "${RKC_ALLOW_RESTARTS:-0}" \
        --expect "${RKC_CRASH_EXPECT:-}" || { [ "$rc" -eq 0 ] && rc=5; }
  fi
  exit "$rc"
}
trap _rkc_crash_check EXIT

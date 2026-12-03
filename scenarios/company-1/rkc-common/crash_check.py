#!/usr/bin/env python3
"""crash_check.py -- did RavenDB crash during this RKC test?  Run on the machine that hosts the lab
(every RKC run.sh calls it on exit, through crash_check.sh, whether the test passed or failed).

For every container on the lab's docker network:
  * OOM      -- the kernel killed a process for memory (docker's State.OOMKilled)       -> FAIL
  * restarts -- systemd restarted ravendb after it died (NRestarts; a planned
                `systemctl restart` does not count)                                   -> FAIL above --allow-restarts
  * the server logs, every line that mentions an exception or has level ERROR / FATAL:
      FAIL for FATAL lines and for exceptions from the revisions code, Voron (storage),
      corruption, out of memory, access violations, and unhandled exceptions that are not
      a broken connection (the tests cut nodes off, upgrade and restart them on purpose);
      lines matching --expect (errors the test causes on purpose) are only listed;
      every other exception is only listed (type, count, first line) -- RavenDB logs some
      harmless ones (license file, DNS of its own URL at startup, ...).

Exit 0 = nothing found, 1 = a crash or a serious exception, 2 = could not check.
"""
import argparse
import collections
import json
import re
import subprocess
import sys

SERIOUS = re.compile(
    r"\|FATAL\||Revisions?KeyCleaner|revisions key cleanup|RevisionsStorage|Voron\.Exceptions|VoronUnrecoverable"
    r"|DataCorruption|Corrupt|Catastrophic|Unrecoverable|OutOfMemoryException|InsufficientExecutionStack"
    r"|AccessViolation|StackOverflow", re.I)
# RavenDB says "unhandled exception" also when a replication / cluster connection breaks -- which the
# tests cause on purpose (a node cut off, upgraded, restarted).  Serious only when it is NOT a broken
# connection.
UNHANDLED = re.compile(r"Unhandled exception|UnhandledException", re.I)
BROKEN_CONNECTION = re.compile(r"EndOfStream|Stream ended|IOException|SocketException|TimeoutException"
                               r"|TaskCanceled|OperationCanceled|connection (was )?(closed|reset|aborted)", re.I)
EXC_TYPE = re.compile(r"\b((?:[A-Z][A-Za-z0-9_]*\.)*[A-Z][A-Za-z0-9_]*Exception)\b")
STACK_FRAME = re.compile(r"^\s+at\s")


def sh(args):
    return subprocess.run(args, capture_output=True, text=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--network", default="ravendb-qa")
    ap.add_argument("--log-dir", default="/var/log/ravendb/logs")
    ap.add_argument("--allow-restarts", type=int, default=0, help="restarts the test causes on purpose (per node)")
    ap.add_argument("--expect", default="",
                    help="regex: log lines the test causes on purpose (RKC9: the disk full) -- listed, not serious")
    ap.add_argument("--json", help="also write the result here")
    a = ap.parse_args()
    expect = re.compile(a.expect, re.I) if a.expect else None

    r = sh(["docker", "network", "inspect", a.network, "-f", "{{range .Containers}}{{.Name}} {{end}}"])
    if r.returncode != 0:
        print("crash check: no lab network %s -- nothing to check" % a.network)
        return 0
    nodes = sorted(r.stdout.split())
    if not nodes:
        print("crash check: no container on %s -- nothing to check" % a.network)
        return 0

    problems, result = [], {}
    for n in nodes:
        info = {}
        r = sh(["docker", "inspect", "-f", "{{.State.OOMKilled}} {{.State.Status}} {{.RestartCount}}", n])
        if r.returncode != 0:
            print("crash check: cannot inspect %s: %s" % (n, r.stderr.strip()))
            return 2
        oom, status, docker_restarts = r.stdout.split()
        info.update(oom_killed=oom == "true", status=status, docker_restarts=int(docker_restarts))
        if info["oom_killed"]:
            problems.append("%s: a process was killed for memory (OOMKilled) -- docker/dmesg say which" % n)
        if info["docker_restarts"]:
            problems.append("%s: the container restarted %d time(s)" % (n, info["docker_restarts"]))

        if status == "running":
            r = sh(["docker", "exec", n, "systemctl", "show", "ravendb", "-p", "NRestarts", "--value"])
            nr = int(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip().isdigit() else None
            info["systemd_restarts"] = nr
            if nr is None:
                problems.append("%s: could not read ravendb's restart count (%s)" % (n, (r.stderr or r.stdout).strip()[:200]))
            elif nr > a.allow_restarts:
                problems.append("%s: systemd restarted ravendb %d time(s) after it died (allowed: %d)"
                                % (n, nr, a.allow_restarts))

            r = sh(["docker", "exec", n, "sh", "-c",
                    "grep -hE 'Exception|EXCEPTION|\\|ERROR\\||\\|FATAL\\|' %s/* 2>/dev/null || true" % a.log_dir])
            types = collections.Counter()
            first = {}
            serious = []
            for line in r.stdout.splitlines():
                if STACK_FRAME.match(line) or line.startswith("Time, Thread, Level"):   # 6.2's csv header
                    continue
                m = EXC_TYPE.search(line)
                key = m.group(1) if m else ("FATAL" if "|FATAL|" in line else "ERROR")
                types[key] += 1
                first.setdefault(key, line.strip()[:400])
                if expect and expect.search(line):
                    continue   # caused on purpose by the test; still counted in the list above
                if SERIOUS.search(line) or (UNHANDLED.search(line) and not BROKEN_CONNECTION.search(line)):
                    serious.append(line.strip()[:600])
            info["exceptions"] = {k: {"count": c, "first": first[k]} for k, c in types.most_common()}
            info["serious_lines"] = serious[:20]
            info["serious_count"] = len(serious)
            if serious:
                problems.append("%s: %d serious log line(s), first: %s" % (n, len(serious), serious[0]))
        result[n] = info

    print("crash check (%s):" % ", ".join(nodes))
    for n, info in result.items():
        print("  %s: OOMKilled=%s, container restarts=%s, ravendb restarts by systemd=%s, serious log lines=%s"
              % (n, info["oom_killed"], info["docker_restarts"], info.get("systemd_restarts", "?"),
                 info.get("serious_count", "?")))
        for k, e in list(info.get("exceptions", {}).items())[:15]:
            print("      %6d x %s   e.g. %s" % (e["count"], k, e["first"][:220]))
    if a.json:
        with open(a.json, "w") as f:
            json.dump({"problems": problems, "nodes": result}, f, indent=2)
    if problems:
        print("CRASH CHECK FAILED:")
        for p in problems:
            print("  - " + p)
        return 1
    print("crash check: OK -- no crash, no unplanned restart, no serious exception")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Check the backup decision log after a server restart: the startup hold, then the overdue backup.

Reads the snapshot (first message) of the decision log WebSocket,
    wss://<node>/admin/periodic-backup/decision-log/watch
The log lives in memory, so after a restart it holds only what happened since.  Needs the
websocket-client package (in the ravendb client venv, ~/.ravendb_ansible).

Rules (startup = the server's StartUpTime, hold = startup + grace):
  * the registered slot falls inside the hold (otherwise the test proves nothing);
  * a server entry with detail "Startup" (the hold) is logged after startup, and not after the hold;
  * the task did not start before the hold ended;
  * the task started within runner + slack seconds after the hold ended (the first runner check).
Exits 1 if any rule fails.
"""
import argparse
import datetime as dt
import json
import sys

import websocket

CATEGORIES = ["Waiting", "HeldBack", "Started", "Completed", "Failed", "Cancelled"]


def ts(value):
    return dt.datetime.fromisoformat(value[:19])


def category(entry):
    c = entry.get("Category")
    return CATEGORIES[c] if isinstance(c, int) else c


def read_snapshot(url, cert, ca):
    ws = websocket.create_connection(url, timeout=30, sslopt={"certfile": cert, "ca_certs": ca})
    try:
        while True:
            message = ws.recv()
            try:
                data = json.loads(message)
            except (TypeError, ValueError):
                continue  # heartbeat
            if data.get("Type") == "Error":
                raise RuntimeError("decision log error: %s" % data.get("Exception"))
            if data.get("Type") == "Snapshot":
                return data
    finally:
        ws.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--cert", required=True)
    ap.add_argument("--ca", required=True)
    ap.add_argument("--task-id", type=int, required=True)
    ap.add_argument("--startup", required=True, help="the server's StartUpTime (UTC)")
    ap.add_argument("--slot", required=True, help="the registered slot (UTC)")
    ap.add_argument("--grace", type=int, required=True)
    ap.add_argument("--runner", type=int, required=True)
    ap.add_argument("--slack", type=int, required=True)
    ap.add_argument("--dump", help="save the snapshot JSON here")
    a = ap.parse_args()

    startup, slot = ts(a.startup), ts(a.slot)
    hold_end = startup + dt.timedelta(seconds=a.grace)
    latest = hold_end + dt.timedelta(seconds=a.runner + a.slack)

    snapshot = read_snapshot(a.url, a.cert, a.ca)
    if a.dump:
        with open(a.dump, "w") as f:
            json.dump(snapshot, f, indent=2)
    entries = snapshot.get("Entries") or []

    holds = [e for e in entries if e.get("Source") in ("Server", 0) and "startup" in (e.get("Detail") or "").lower()]
    task = [e for e in entries if e.get("TaskId") == a.task_id]
    started = sorted((e for e in task if category(e) == "Started"), key=lambda e: e["FirstTime"])

    print("startup   %s UTC" % startup.isoformat())
    print("slot      %s UTC  (%+ds after startup)" % (slot.isoformat(), (slot - startup).total_seconds()))
    print("hold end  %s UTC  (overdue backup due by %s)" % (hold_end.isoformat(), latest.isoformat()))
    print("\n%-19s  %-19s  %5s  %-9s  %-6s  %-10s  %s" % ("first (UTC)", "last (UTC)", "count", "category", "source", "detail", "reason"))
    for e in sorted(holds + task, key=lambda e: e["FirstTime"]):
        print("%-19s  %-19s  %5s  %-9s  %-6s  %-10s  %s" % (
            e["FirstTime"][:19], e["LastTime"][:19], e.get("Count"), category(e),
            e.get("Source"), e.get("Detail") or "", e.get("Reason") or ""))

    errors = []
    if not startup < slot < hold_end:
        errors.append("the slot %s is not inside the hold (%s .. %s) -- the test proves nothing" % (slot, startup, hold_end))
    if not holds:
        errors.append("no server entry with detail 'Startup' in the decision log")
    else:
        if ts(holds[0]["FirstTime"]) < startup - dt.timedelta(seconds=5):
            errors.append("the Startup entry begins at %s, before the server started" % holds[0]["FirstTime"][:19])
        if ts(holds[-1]["LastTime"]) > hold_end:
            errors.append("the Startup entry was still logged at %s, after the hold ended" % holds[-1]["LastTime"][:19])
    if not started:
        errors.append("the task (TaskId %d) never started" % a.task_id)
    else:
        first = ts(started[0]["FirstTime"])
        if first < hold_end:
            errors.append("the task started at %s, during the hold (ends %s)" % (first, hold_end))
        elif first > latest:
            errors.append("the task started at %s, %ds after the hold ended (allowed %ds)"
                          % (first, (first - hold_end).total_seconds(), a.runner + a.slack))
        else:
            print("\noverdue backup started %ds after the hold ended" % (first - hold_end).total_seconds())

    if errors:
        print("\nFAIL (%d):" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("\nPASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())

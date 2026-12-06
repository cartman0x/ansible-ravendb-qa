#!/usr/bin/env python3
"""Check the backup decision log for the databases of server_wide_switch_idle.

Reads the snapshot (first message) of the decision log WebSocket,
    wss://<node>/admin/periodic-backup/decision-log/watch
Needs the websocket-client package (in the ravendb client venv, ~/.ravendb_ansible).

Rules, per database (entries of --task logged since --since):
  * Waiting "The task is disabled." is logged for each disable (the switch and the edit): --disables times;
  * the task never Started, Completed or Failed (no backup ran).
Exits 1 if any rule fails.
"""
import argparse
import json
import sys

import websocket

CATEGORIES = ["Waiting", "HeldBack", "Started", "Completed", "Failed", "Cancelled"]
DISABLED = "The task is disabled."


def category(entry):
    c = entry.get("Category")
    return CATEGORIES[c] if isinstance(c, int) else c


def read_snapshot(url, cert, ca):
    ws = websocket.create_connection(url, timeout=30, sslopt={"certfile": cert, "ca_certs": ca})
    try:
        while True:
            try:
                data = json.loads(ws.recv())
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
    ap.add_argument("--db", action="append", required=True)
    ap.add_argument("--task", required=True, help="the task's name on the database, e.g. 'Server Wide Backup, x'")
    ap.add_argument("--since", required=True, help="UTC, e.g. 2026-12-06T08:00:00")
    ap.add_argument("--disables", type=int, default=2)
    ap.add_argument("--dump", help="save the snapshot JSON here")
    a = ap.parse_args()

    snapshot = read_snapshot(a.url + "?take=1024", a.cert, a.ca)
    if a.dump:
        with open(a.dump, "w") as f:
            json.dump(snapshot, f, indent=2)
    entries = [e for e in snapshot.get("Entries") or []
               if e.get("Database") in a.db and e.get("TaskName") == a.task and e["LastTime"][:19] >= a.since[:19]]

    print("%-19s  %-19s  %5s  %-26s  %-9s  %-20s  %s" % ("first (UTC)", "last (UTC)", "count", "database", "category", "detail", "reason"))
    for e in sorted(entries, key=lambda e: e["FirstTime"]):
        print("%-19s  %-19s  %5s  %-26s  %-9s  %-20s  %s" % (
            e["FirstTime"][:19], e["LastTime"][:19], e.get("Count"), e["Database"], category(e),
            e.get("Detail") or "", e.get("Reason") or ""))

    errors = []
    for db in a.db:
        mine = [e for e in entries if e["Database"] == db]
        disabled = [e for e in mine if category(e) == "Waiting" and e.get("Reason") == DISABLED]
        logged = sum(e.get("Count") or 1 for e in disabled)
        if logged < a.disables:
            errors.append("%s: Waiting '%s' logged %d times, expected %d (one per disable)"
                          % (db, DISABLED, logged, a.disables))
        ran = [e for e in mine if category(e) in ("Started", "Completed", "Failed")]
        if ran:
            errors.append("%s: a backup ran -- %s at %s" % (db, category(ran[0]), ran[0]["FirstTime"][:19]))

    if errors:
        print("\nFAIL (%d):" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("\nPASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())

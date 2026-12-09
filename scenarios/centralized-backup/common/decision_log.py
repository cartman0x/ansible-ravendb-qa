#!/usr/bin/env python3
"""Read the backup decision log of one node, print it as a table and save it as JSON.

Reads the snapshot (first message) of the decision log WebSocket,
    wss://<node>/admin/periodic-backup/decision-log/watch?take=<n>
The log lives in memory: after a restart it holds only what happened since.  Needs the
websocket-client package (in the ravendb client venv, ~/.ravendb_ansible).

Filters (all optional, combined with AND):
  --db NAME       repeatable; also matches the shards of NAME (NAME$0, NAME$1, ...)
  --task-id N     repeatable
  --task NAME     repeatable; task name as the database sees it (a server-wide task is
                  "Server Wide Backup, <name>")
  --since UTC     entries whose LastTime >= since
  --category C    repeatable (Waiting, HeldBack, Started, Completed, Failed, Cancelled)

--out FILE writes {"Summary": ..., "Entries": [...]} with Category as a name, sorted by FirstTime;
the scenario playbooks read it with from_json and assert on it.
"""
import argparse
import json
import sys

import websocket

CATEGORIES = ["Waiting", "HeldBack", "Started", "Completed", "Failed", "Cancelled"]


def category(entry):
    c = entry.get("Category")
    return CATEGORIES[c] if isinstance(c, int) and c < len(CATEGORIES) else c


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


def db_matches(name, wanted):
    return not wanted or any(name == w or name.startswith(w + "$") for w in wanted)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--node-url", required=True, help="https://1a.<domain>")
    ap.add_argument("--cert", required=True)
    ap.add_argument("--ca", required=True)
    ap.add_argument("--take", type=int, default=4096)
    ap.add_argument("--db", action="append", default=[])
    ap.add_argument("--task-id", type=int, action="append", default=[])
    ap.add_argument("--task", action="append", default=[])
    ap.add_argument("--since", default="")
    ap.add_argument("--category", action="append", default=[])
    ap.add_argument("--out", help="write the filtered log here as JSON")
    a = ap.parse_args()

    url = a.node_url.replace("https://", "wss://", 1).rstrip("/") + "/admin/periodic-backup/decision-log/watch?take=%d" % a.take
    snapshot = read_snapshot(url, a.cert, a.ca)

    entries = []
    for e in snapshot.get("Entries") or []:
        e["Category"] = category(e)
        if not db_matches(e.get("Database") or "", a.db):
            continue
        if a.task_id and e.get("TaskId") not in a.task_id:
            continue
        if a.task and e.get("TaskName") not in a.task:
            continue
        if a.since and (e.get("LastTime") or "")[:19] < a.since[:19]:
            continue
        if a.category and e["Category"] not in a.category:
            continue
        entries.append(e)
    entries.sort(key=lambda e: e.get("FirstTime") or "")

    fmt = "%-19s  %-19s  %5s  %-28s  %-30s  %-9s  %-18s  %s"
    print(fmt % ("first (UTC)", "last (UTC)", "count", "database", "task", "category", "detail", "reason"))
    for e in entries:
        print(fmt % ((e.get("FirstTime") or "")[:19], (e.get("LastTime") or "")[:19], e.get("Count"),
                     e.get("Database") or "-", (e.get("TaskName") or "-")[:30], e["Category"],
                     e.get("Detail") or "", e.get("Reason") or ""))
    print("\n%d entries; summary: %s" % (len(entries), json.dumps(snapshot.get("Summary"))))

    if a.out:
        with open(a.out, "w") as f:
            json.dump({"Summary": snapshot.get("Summary"), "Entries": entries}, f, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())

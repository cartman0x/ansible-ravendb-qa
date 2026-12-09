#!/usr/bin/env python3
"""Check queue_five_dbs_one_slot's three rounds from the backup folders and the decision log.

  --folders FILE  folder names in the shared backup folder, one per line
                  (<yyyy-MM-dd-HH-mm-ss>.ravendb-<db>-<node>-backup)
  --log FILE      common/decision_log.py --out for the five databases
  --slot S1 --slot S2 --slot S3, --db (x5), --runner-secs

Rules, per round r (slot Sr .. Sr + period):
  * each database has exactly one Started and one folder in the round;
  * folder stamp == Sr when it Started within --runner-secs of Sr, else its real start (+-5 s);
  * round 2: every database was refused a place at Sr (a ConcurrentBackup row);
  * rounds 1 and 3: every database started within --runner-secs of the slot (round 3: the late start in
    round 2 didn't shift the schedule).
Exits 1 if any rule fails.
"""
import argparse
import datetime as dt
import json
import re
import sys

FOLDER = re.compile(r"^(\d{4}-\d\d-\d\d-\d\d-\d\d-\d\d)\.ravendb-(.+)-[A-Z]-backup$")


def ts(s):
    return dt.datetime.fromisoformat(s[:19])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--folders", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--slot", action="append", required=True)
    ap.add_argument("--db", action="append", required=True)
    ap.add_argument("--runner-secs", type=int, default=60)
    a = ap.parse_args()

    slots = [ts(s) for s in a.slot]
    period = slots[1] - slots[0]
    folders = []
    for line in open(a.folders):
        m = FOLDER.match(line.strip())
        if m:
            folders.append((dt.datetime.strptime(m.group(1), "%Y-%m-%d-%H-%M-%S"), m.group(2)))
    entries = json.load(open(a.log))["Entries"]
    errors = []
    print("%-5s %-8s %-19s %-19s %s" % ("round", "db", "started", "folder stamp", "verdict"))
    for r, slot in enumerate(slots, 1):
        end = slot + period
        for db in a.db:
            started = [ts(e["FirstTime"]) for e in entries
                       if e["Database"] == db and e["Category"] == "Started" and slot <= ts(e["FirstTime"]) < end]
            stamps = [t for t, d in folders if d == db and slot <= t < end]
            verdict = "ok"
            if len(started) != 1 or len(stamps) != 1:
                verdict = "%d Started, %d folders" % (len(started), len(stamps))
            else:
                late = (started[0] - slot).total_seconds()
                want = slot if late <= a.runner_secs else started[0]
                if abs((stamps[0] - want).total_seconds()) > (0 if want == slot else 5):
                    verdict = "stamped %s, want %s (started %+ds)" % (stamps[0], want, late)
                elif r != 2 and late > a.runner_secs:
                    verdict = "started %ds after the slot" % late
            if r == 2 and not any(e["Database"] == db and e.get("Detail") == "ConcurrentBackup"
                                  and ts(e["LastTime"]) >= slot for e in entries):
                verdict += "; never refused a place at the slot"
            if verdict != "ok":
                errors.append("round %d %s: %s" % (r, db, verdict))
            print("%-5d %-8s %-19s %-19s %s" % (r, db, started[0] if started else "-", stamps[0] if stamps else "-", verdict))
    if errors:
        print("\nFAIL (%d):" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("\nPASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())

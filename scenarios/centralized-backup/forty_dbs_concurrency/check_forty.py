#!/usr/bin/env python3
"""Check one slot of many databases backing up under a concurrency limit (forty_dbs_concurrency).

Inputs (JSON files):
  --statuses  {db: PeriodicBackupStatus} -- from GET /periodic-backup/status (works on 7.2 too);
  --log       optional: common/decision_log.py --out for these databases (the new runner only);
  --folders   {db: [folder names]} -- the backup folders written (one per backup).

Timing comes from the statuses, so 7.2.x and the new runner are measured the same way: a backup
started at LocalBackup.LastFullBackup (LastFullBackupInternal is the slot when it started within a
runner period) and took DurationInMs.

Rules:
  * every database backed up exactly once for the slot (one folder, LastFullBackupInternal >= slot);
  * never more than --limit backups at the same time;
  * folder stamp: the slot when it started within --runner-secs of it, else its real start (+-5 s);
  * with --log: never more than --limit Started-but-not-Completed; each database one Started;
    every database that didn't start at the slot has a ConcurrentBackup Waiting row; each start after
    the first --limit follows a Completed within --follow-secs (a start within --runner-secs of the
    slot counts as on time).
Prints delay of the last start and the total (last end - slot).  Exits 1 if any rule fails.
"""
import argparse
import datetime as dt
import json
import sys


def ts(s):
    return dt.datetime.fromisoformat(s[:23])  # to the millisecond: back-to-back backups are ms apart


def max_overlap(intervals):
    events = sorted([(a, 1) for a, _ in intervals] + [(b, -1) for _, b in intervals], key=lambda e: (e[0], e[1]))
    cur = best = 0
    for _, d in events:
        cur += d
        best = max(best, cur)
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slot", required=True)
    ap.add_argument("--limit", type=int, required=True)
    ap.add_argument("--statuses", required=True)
    ap.add_argument("--folders", required=True)
    ap.add_argument("--log")
    ap.add_argument("--runner-secs", type=int, default=60)
    ap.add_argument("--follow-secs", type=int, default=10)
    a = ap.parse_args()

    slot = ts(a.slot)
    statuses = json.load(open(a.statuses))
    folders = json.load(open(a.folders))
    errors, runs = [], {}
    for db, st in sorted(statuses.items()):
        start = st.get("LastFullBackupInternal")
        if not start or ts(start) < slot:
            errors.append("%s: no backup for the slot (last full %s)" % (db, start))
            continue
        start = ts(start)
        # LastFullBackupInternal is the slot for a start within a runner period; LocalBackup has the real start
        real = ts((st.get("LocalBackup") or {}).get("LastFullBackup") or st["LastFullBackupInternal"])
        runs[db] = (real, real + dt.timedelta(milliseconds=st.get("DurationInMs") or 0))
        fs = folders.get(db, [])
        if len(fs) != 1:
            errors.append("%s: %d backup folders %s (want 1)" % (db, len(fs), fs))
            continue
        stamp = dt.datetime.strptime(fs[0][:19], "%Y-%m-%d-%H-%M-%S")
        if (start - slot).total_seconds() <= a.runner_secs:
            if stamp != slot:
                errors.append("%s: started on time (%s) but the folder is stamped %s, not the slot" % (db, start, stamp))
        elif abs((stamp - start).total_seconds()) > 5:
            errors.append("%s: started late (%s) but the folder is stamped %s, not the real start" % (db, start, stamp))

    if runs:
        peak = max_overlap(list(runs.values()))
        if peak > a.limit:
            errors.append("status times: %d backups overlapped (limit %d)" % (peak, a.limit))
        last_start = max(s for s, _ in runs.values())
        last_end = max(e for _, e in runs.values())
        print("databases backed up: %d / %d; peak at once (status times): %d" % (len(runs), len(statuses), peak))
        print("delay of the last one: %ds; total: %ds; mean backup %.1fs"
              % ((last_start - slot).total_seconds(), (last_end - slot).total_seconds(),
                 sum((e - s).total_seconds() for s, e in runs.values()) / len(runs)))

    if a.log:
        entries = json.load(open(a.log))["Entries"]
        started = sorted((e for e in entries if e["Category"] == "Started"), key=lambda e: e["FirstTime"])
        done = sorted((e for e in entries if e["Category"] in ("Completed", "Failed", "Cancelled")), key=lambda e: e["FirstTime"])
        intervals = []
        for db in statuses:
            s = [e for e in started if e["Database"] == db]
            d = [e for e in done if e["Database"] == db]
            if len(s) != 1:
                errors.append("%s: %d Started entries (want 1)" % (db, len(s)))
            if s and d:
                intervals.append((ts(s[0]["FirstTime"]), ts(d[-1]["FirstTime"])))
        peak = max_overlap(intervals) if intervals else 0
        print("peak at once (decision log): %d" % peak)
        if peak > a.limit:
            errors.append("decision log: %d backups running at once (limit %d)" % (peak, a.limit))
        late = [e for e in started if (ts(e["FirstTime"]) - slot).total_seconds() > a.runner_secs]
        waited = {e["Database"] for e in entries if e.get("Detail") == "ConcurrentBackup"}
        for e in late:
            if e["Database"] not in waited:
                errors.append("%s: started late without a ConcurrentBackup wait" % e["Database"])
            prev = [d for d in done if d["FirstTime"] <= e["FirstTime"]]
            gap = (ts(e["FirstTime"]) - ts(prev[-1]["FirstTime"])).total_seconds() if prev else None
            if gap is None or gap > a.follow_secs:
                errors.append("%s: started %s, %s s after the last completion (allowed %d)" % (e["Database"], e["FirstTime"][:19], gap, a.follow_secs))
        print("waited for a place: %d databases" % len(waited))

    if errors:
        print("\nFAIL (%d):" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("\nPASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())

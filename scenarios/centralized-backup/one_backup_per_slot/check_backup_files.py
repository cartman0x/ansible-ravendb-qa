#!/usr/bin/env python3
"""Check a backup folder against the slots a full + incremental schedule should have produced.

Reads "<size in bytes> <path>" lines on stdin, paths relative to the task's backup folder, e.g.
    209715200 2026-12-02-08-00.ravendb-db1-A-backup/2026-12-02-08-00-12.ravendb-full-backup
(find <folder> -type f -printf '%s %P\n').
Server time must be UTC: RavenDB names the files and folders by the server's local time.

Rules, for slots first_slot + k*incr_every (k = 0 .. slots-1):
  * every slot has exactly one backup file stamped in [slot, slot + tolerance);
  * it is a FULL file when the slot is on the full schedule (minute % full_every == 0) or when it is
    the first slot (a task's first backup is always full); otherwise an INCREMENTAL file
    (--full-every 0: no full schedule, only the first backup is a full);
  * an incremental sits in the same folder as the full before it (a full starts a new folder);
  * an incremental is smaller than max_incr_ratio x the full before it -- one as big as a full
    backed up the whole database again, though its name says incremental;
  * no backup file outside the slots (files after the last slot's window are ignored: the next slot
    may fire while we list).
Exits 1 if any rule fails.
"""
import argparse
import datetime as dt
import re
import sys

# e.g. 2026-12-03-12-30-00.ravendb-one_backup_per_slot-A-backup/2026-12-03-12-35-00.ravendb-incremental-backup
FILE_RE = re.compile(r"(?:^|/)(\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2})\.ravendb-(full|incremental)-backup$")


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" if unit == "B" else "%.1f %s") % (n, unit)
        n /= 1024.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--first-slot", required=True, help="UTC, e.g. 2026-12-02T08:05:00")
    ap.add_argument("--slots", type=int, required=True)
    ap.add_argument("--incr-every", type=int, required=True, help="minutes")
    ap.add_argument("--full-every", type=int, required=True, help="minutes; 0 = no full schedule")
    ap.add_argument("--tolerance-sec", type=int, default=240)
    ap.add_argument("--max-incr-ratio", type=float, default=0.1, help="incremental size / size of the full before it")
    a = ap.parse_args()

    first = dt.datetime.fromisoformat(a.first_slot[:19])
    step = dt.timedelta(minutes=a.incr_every)
    tol = dt.timedelta(seconds=a.tolerance_sec)
    slots = [first + k * step for k in range(a.slots)]
    horizon = slots[-1] + step

    files, other = [], []
    for line in sys.stdin:
        if not line.strip():
            continue
        size, path = line.split(None, 1)
        path = path.strip()
        m = FILE_RE.search(path)
        if not m:
            other.append(path)
            continue
        folder = path.rsplit("/", 1)[0] if "/" in path else ""
        files.append({"path": path, "ts": dt.datetime.strptime(m.group(1), "%Y-%m-%d-%H-%M-%S"), "kind": m.group(2), "folder": folder, "size": int(size)})
    files.sort(key=lambda f: f["ts"])

    errors, rows, used = [], [], set()
    last_full_folder, last_full_size = None, None
    for i, s in enumerate(slots):
        want = "full" if i == 0 or (a.full_every and s.minute % a.full_every == 0) else "incremental"
        hits = [f for f in files if s <= f["ts"] < s + tol]
        used.update(id(f) for f in hits)
        if not hits:
            rows.append((s, want, "-", "-", "MISSING"))
            errors.append("%s: no backup file (want %s)" % (s, want))
            continue
        if len(hits) > 1:
            errors.append("%s: %d backup files: %s" % (s, len(hits), ", ".join(f["path"] for f in hits)))
        f = hits[0]
        verdict = "ok"
        if f["kind"] != want:
            verdict = "WRONG KIND"
            errors.append("%s: got %s, want %s (%s)" % (s, f["kind"], want, f["path"]))
        if f["kind"] == "full":
            last_full_folder, last_full_size = f["folder"], f["size"]
        else:
            if last_full_folder is not None and f["folder"] != last_full_folder:
                verdict = "WRONG FOLDER"
                errors.append("%s: incremental in %r, the last full is in %r" % (s, f["folder"], last_full_folder))
            if last_full_size and f["size"] >= a.max_incr_ratio * last_full_size:
                verdict = "TOO BIG"
                errors.append("%s: incremental is %s, %.0f%% of the full before it (%s) -- allowed < %.0f%%"
                              % (s, human(f["size"]), 100.0 * f["size"] / last_full_size, human(last_full_size), 100 * a.max_incr_ratio))
        late = int((f["ts"] - s).total_seconds())
        rows.append((s, want, "%s +%ds" % (f["kind"], late), human(f["size"]), verdict))

    extra = [f for f in files if id(f) not in used and f["ts"] < horizon]
    for f in extra:
        errors.append("unexpected backup file outside every slot: %s" % f["path"])

    print("%-19s  %-11s  %-20s  %9s  %s" % ("slot (UTC)", "want", "got", "size", "verdict"))
    for s, want, got, size, verdict in rows:
        print("%-19s  %-11s  %-20s  %9s  %s" % (s.isoformat(), want, got, size, verdict))
    n_full = sum(1 for f in files if f["kind"] == "full" and f["ts"] < horizon)
    n_incr = sum(1 for f in files if f["kind"] == "incremental" and f["ts"] < horizon)
    print("\nslots=%d  full files=%d  incremental files=%d  other files=%d" % (len(slots), n_full, n_incr, len(other)))
    if errors:
        print("\nFAIL (%d):" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("\nPASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())

# Revisions key cleanup tests (RKC)

These tests cover the PR **RavenDB-27675** ("Move revisions stored under 6.2 keys to hashed
keys"). It adds the **revisions key cleanup**: a one-time migration that runs the first time a
6.2 database loads on a build that has it. The cleanup reports its progress only in the server log.

Each RKC test follows the same steps:

1. Write a dataset on **6.2**.
2. Upgrade **in place** to the build under test.
3. Wait for the cleanup to finish.
4. Check that nothing was lost or changed: documents, revisions, attachments and tombstones.
5. Restart, and check that the cleanup does not run again.

RKC4 is the exception: it reproduces the bug itself.

| Test | What it checks | Lab | Time |
|---|---|---|---|
| `RKC1` | Smoke test: 5 documents with 5 revisions each | 1 node | minutes |
| `RKC2` | Dataset 3: revisions with attachments, plus ~100k revision tombstones. Every revision is checked. The tombstone cleaner runs during the cleanup and must keep every revision tombstone. | 1 node | minutes |
| `RKC3` | Dataset 2: 60.9M documents + 239.1M revisions = 300M, 15M tombstones, 500k attachments | 1 node | ~13 h on kaiju; days on a laptop |
| `RKC4` | **The bug itself**: a 6.2 hub and sink are upgraded, then the hub sends everything again | 2x2 | ~20-30 min |
| `RKC5` | Dataset 4: 3 databases (RKC3's shapes scaled down, ~6M revisions each) clean up **at once**, plus a bystander database taking user writes. Reports CPU, memory and disk I/O of the server and the bystander's write latency (idle / during / after), per-db cleanup time; checks the data of every db. | 1 node | ~1 h on a laptop |
| `RKC6` | **Restart in the middle of the cleanup**: a graceful restart while it walks documents, a SIGKILL while it walks revision tombstones. The progress lines must show it continued, not started over. Small dataset (200k revisions, ~200k tombstones, attachments). | 1 node | minutes |
| `RKC7` | Dataset 1: a few documents with **millions of revisions each** (laptop: 4 x 2.5M + one doc 1M over a keep-1000 limit; `-e d1_profile=kaiju`: 10 x 10M + 5M). Writes and enforce on the over-limit doc while the cleanup has not reached it must not prune it; enforce after the cleanup brings it to exactly its limit. Reports the cleanup's timeline per document, CPU / memory / disk I/O, and the latency of user writes to the same database. | 1 node | hours on a laptop (estimate) |
| `RKC8` | **Rolling upgrade under load**: a 3-node 6.2 cluster (4M revisions, replicated) is upgraded one node at a time while a writer keeps updating 2000 of the documents the cleanup walks, on each document's home node. Every node must end with the same revisions: untouched documents as on 6.2, written ones with exactly the seeded + accepted writes. Also: no HTTP 500, no conflicts, no orphans, tombstones unchanged; and a check that the overlap really happened. | 1x3 | ~1 h (estimate) |
| `RKC9` | **Disk full in the middle of the cleanup**: the database sits on its own small filesystem (a loop-mounted ext4 image inside the container), which is filled once the cleanup is running. The server must stay up; after the space is freed and the server restarted, the cleanup must finish with every revision, attachment and tombstone intact. Reports how the database and a user write answered while the disk was full. | 1 node | ~20-30 min (estimate) |
| `RKC10` | **Databases bigger than memory**: RKC5 (3 databases cleaning up at once, CPU / memory / disk / write latency) at 2x the size, ~12 GB of data, in a container capped at 8 GB (`RKC10_MEMORY`), **on a disk capped like a cloud volume (AWS gp3 baseline): 3000 IOPS, 125 MB/s** (applied right before the upgrade, so the 6.2 seed runs at full speed). The cleanup has to read from a slow disk, as it does on customer cloud servers whose database is bigger than RAM. It also times user writes to one of the databases **while it is being cleaned**, not only to the bystander. Before the upgrade it measures a **15-minute baseline on 6.2** (same disk cap, same write probes, no cleanup), so the cleanup window's write latency and disk use can be compared with it. Every other test runs with the data in memory. | 1 node | ~5 h on kaiju (estimate; the earlier 24 GB / 1500 IOPS did not finish in 12 h) |
| `RKC12` | **Restore a 6.2 snapshot on the new build**: a snapshot backup taken on 6.2 (RKC2-like data: attachments, ~200k revision tombstones, docs over their limit) is restored on the build under test. The key cleanup must start for the restored database. It is skipped if the restored database record already says "hashed". Also checks: **every revision read by change vector** (through the key the cleanup moves), revision tombstones kept when the tombstone cleaner runs right after the restore, no re-run after a restart, and pruning on the next write. | 1 node | ~15-20 min (estimate) |
| `RKC14` | **A database created on 5.4**: created and written on 5.4 (revisions, attachments, ~50k revision tombstones in the 5.4 format, deleted documents whose revisions remain), upgraded to 6.2 and written again (the same documents get 6.2 revisions; Pruned gets 6.2-format tombstones too), then upgraded to the build under test. Every revision is read by change vector; the 5.4 tombstones, which the cleanup skips, must be kept while it runs and deleted by the tombstone cleaner afterwards. 5.4 version: `RKC14_V54` (default 5.4.214). | 1 node | ~20-30 min (estimate) |
| `RKC15` | **Operations while the key cleanup runs**: purge-on-delete, writes to collections with different revisions settings, and a restart, all in one cleanup. A script inside the container follows the cleanup's progress line and acts at two moments: on the filler it purges documents the cleanup already moved and ones it hasn't reached (some written again right away), and writes documents it hasn't reached (nothing may be pruned yet); on the big in-progress document it purges that document and restarts RavenDB (the cleanup must continue, not start over). The disk is capped (as in RKC10) so the cleanup lasts long enough. Checks: every purge 204 and write 201, no purged revision left by id or by any old change vector, attachments and revision tombstones exact, no orphans, and after the cleanup each collection's setting gives exactly its count. A missed moment fails as NOT TESTED. | 1 node | ~45 min (estimate) |


## Running a test

From the repo root:

```bash
scenarios/company-1/RKC1/run.sh 6.2.20 builds/raven-prNNN.deb
```

- **Arguments:**
  - the 6.2 version to start from;
  - the build to upgrade to. That is the `.deb` under test, or, for RKC4, a released version such as `7.2.7`, which is downloaded.
- **What `run.sh` does:** it builds a fresh lab (teardown, provision, install 6.2, form the cluster), then runs the test's `rkcN.yml`.
- **Extra flags:** anything after the two arguments is passed to `ansible-playbook`, for example `-e debug=true`.
- **Memory limit:** put `CONTAINER_MEMORY=10g` in front of the command to set the node's memory limit.

A passing run ends with a `RESULT ... PASSED` summary. A failed check stops the run with a
message that says what differed.

## Running several tests

```bash
scenarios/company-1/run_all.sh 6.2.20 builds/raven-prNNN.deb                       # RKC1 RKC2 RKC6 RKC4 RKC5 RKC7
scenarios/company-1/run_all.sh 6.2.20 builds/raven-prNNN.deb --tests "RKC1 RKC4-repro RKC4"
```

- **One after another**, never in parallel: every `run.sh` tears down the whole lab first. The script refuses to start while an `ansible-playbook` is running (`--force` to override).
- **Keeps going** after a failure, then prints a summary: each test PASSED / FAILED and how long it took.
- **RKC4 vs RKC4-repro:** RKC4 gets the `.deb` and expects the bug **FIXED**; `RKC4-repro` runs RKC4 against a released version (`--repro-version`, default 7.2.7) and expects it to **REPRODUCE** -- proof the test can catch the bug. Not in the default list.
- **RKC3** is not in the default list (days on a laptop): run it on kaiju (`rkc-common/remote.sh`), or list it explicitly. RKC8 and RKC9 are not in it yet either.
- **Output** in `/tmp/rkc-all-<date>-<time>/` (or `--out`): `<test>.log`, `<test>/` with that test's report files, `summary.txt`.

## RKC4 -- reproducing the bug

The other tests check the cleanup on a single upgraded server. The bug that the PR fixes needs
more than that, so RKC4 rebuilds the PR's own `InterversionTests` flow
(`SetupAffectedSinkAsync`) on a 2x2 lab:

1. **Set up on 6.2:**
   - A hub database on 1a + 1b pulls to a sink on 2a.
   - Some documents are written in a **cluster-wide** transaction (change vector `RAFT:..,TRXN:..`); others are written normally, as controls.
2. **Upgrade the hub:**
   - The sink goes down.
   - The hub is upgraded and gets a new node, 1c, and the hub task moves to it.
   - A 7.2.5-7.2.7 hub writes cluster-wide change vectors in a different form (`RAFT:.., TRXN:..`). The new node sends every revision again, so the sink stores those revisions a second time (**twins**).
3. **Upgrade the sink and check it:**
   - The sink is upgraded, and its revision limit is lowered.
   - The test then writes each document again, deletes all revisions of a document, and enforces the revisions configuration.
   - On 7.2.7, deleting one twin deletes both. The operation then fails with a NullReferenceException or deletes the wrong revision.

```bash
scenarios/company-1/RKC4/run.sh 6.2.20 7.2.7                       # expects REPRODUCED
scenarios/company-1/RKC4/run.sh 6.2.20 builds/raven-prNNN.deb      # expects FIXED
```

The run prints one line per check (`BUG` / `OK`) and saves the results to `/tmp/rkc-repro-<build>.json`.

**Result on 2026-11-14:** on 7.2.7 the bug **reproduced**.

- **Twins:** after the hub sent everything again, each cluster-wide document listed 6 revisions instead of 3.
- **Failing write:** writing such a document past the limit returned HTTP 500, `NullReferenceException` at `RevisionsStorage.DeleteRevisionFromTable` (`RevisionsStorage.cs:933`).
- **Controls:** the normal documents behaved correctly.

**Separate finding: hub access lost on a new node.** The sink's hub-access certificate was registered on 6.2. It is **missing on a node that joins the hub cluster after the upgrade to 7.2.7**:

- 1a and 1b list it, but 1c lists nothing, although all three are at the same cluster index.
- As a result, 1c refuses the sink (403), and nothing is sent again.

RKC4 reports the missing certificate and registers it again as a workaround. This needs to go to DEV as its own issue.

## Tombstones while the key cleanup runs

**DEV, 2026-11-17:** while the key cleanup runs, only **revision** tombstones are kept. The tombstone cleaner may delete the other kinds (attachment and document tombstones).

- RKC2 and RKC3 run the tombstone cleaner as soon as the key cleanup starts. They then check that the **revision** tombstones are exactly as they were on 6.2, and that the total dropped by exactly what that run of the cleaner deleted.
- `/stats` only gives the total, so the tests count each kind from the storage tables (`rkc-common/tombstone_kinds.yml`, reading `Revisions.Tombstones`, `Attachments.Tombstones` and `Collection.Tombstones.*`).
- **First full run on kaiju (2026-11-17):** RKC2 failed on the old check, which required the cleaner to delete nothing. The cleaner deleted 112,635 tombstones. That is exactly the total (212,625) minus the revision-tombstone floor (99,990), so it most likely deleted only non-revision tombstones. The check has been corrected; rerun RKC2 to confirm.

## RKC12 -- restoring a 6.2 snapshot

A customer can take a **snapshot backup** on 6.2 and restore it on the new build. The restored
database holds the same 6.2 keys as an upgraded one, so the key cleanup must run on it.

**Why it can break:** the server skips the cleanup if the storage **or the database record** says
the revisions already have the new keys (`RevisionsKeyCleaner.cs:655`, `DocumentDatabase.cs:525`).
A restore writes the record itself (`AbstractRestoreBackupTask.cs:639`). If that record says "new
keys", the 6.2 keys are never moved, and the server stops looking for them.

1. **On 6.2: write the data and take a snapshot.**
   RKC2's data (revisions with attachments, ~200k revision tombstones, documents over their limit).
   Record every revision, reading each one back **by its change vector**. Take a snapshot, then
   delete the database.
   - Expected: every revision found by its change vector.
2. **Upgrade and restore the snapshot.**
   Right after the restore, run the tombstone cleaner. Print the restored record's supported
   features.
   - Expected: the cleanup starts within 2 minutes. Every revision is as on 6.2 and found by its
     change vector. No revision tombstone is deleted while the cleanup is running.
3. **After the cleanup.**
   - Expected: everything as on 6.2; the tombstone cleaner can now delete every tombstone.
4. **Restart, and write once more to the documents with a limit.**
   - Expected: the cleanup doesn't run again; each document drops back to exactly its limit.

**Why "by change vector":** listing a document's revisions (`/revisions?id=`) goes through a
per-document index, so it can still list a revision whose key the server no longer finds. Reading
by change vector goes through the key itself.

## RKC14 -- a database created on 5.4

Every other test creates its database on 6.2. Many customer databases are older. Data written
before 6.0 is stored differently: revision tombstones from 5.4 have no document id in them, and the
cleanup skips them (`RevisionsKeyCleaner.cs:481`).

```bash
scenarios/company-1/RKC14/run.sh 6.2.20 builds/raven-prNNN.deb
RKC14_V54=5.4.210 scenarios/company-1/RKC14/run.sh 6.2.20 builds/raven-prNNN.deb   # another 5.4
```

The default 5.4 is **5.4.214**, the newest built for the lab's Ubuntu 22.04. `run.sh` runs
`seed54.yml` on 5.4, upgrades to 6.2, then runs `rkc14.yml`. The 5.4 results are passed between the
two in `/tmp/rkc14-from54.json`.

1. **On 5.4: write.** Revisions with attachments, ~50k revision tombstones in the 5.4 format, and
   10 documents deleted so only their revisions remain.
2. **Upgrade to 6.2 and write more** to the same documents, so each holds revisions from both
   versions, and the tombstones come in both formats.
   - Expected: 6.2 shows the 5.4 data unchanged. If not, the test says it is **not the build under
     test**: 6.2's own upgrade is at fault.
3. **Upgrade to the build under test.** Run the tombstone cleaner while the key cleanup runs.
   - Expected: every revision unchanged and found by change vector; every revision tombstone, from
     5.4 and from 6.2, survives the tombstone cleaner.
4. **After the cleanup: run the tombstone cleaner again, restart, write.**
   - Expected: **every** tombstone deleted, the 5.4 ones too (if they stay, they stay forever). The
     cleanup doesn't run again, and the documents drop back to their limit on the next write.

## RKC15 -- operations while the key cleanup runs

One cleanup, three kinds of trouble at once:

- **Purge-on-delete:** deleting a document also deletes all its revisions, at once. That is the
  only revision deletion that **doesn't wait for the cleanup** (`RevisionsStorage.cs:606-607`), so
  it must find each revision under the old key, the new key, or halfway. A revision found under
  neither makes the delete read an empty row (`RevisionsStorage.cs:952-957`), in the same function
  the 7.2.7 bug failed in (RKC4).
- **Other kinds of pruning** (keep N, a cap per write, an age, keep + age, disabled) must **wait**
  until the cleanup has passed the document, then catch up. RKC2 and RKC7 check only "keep N".
- **A restart** right after the document the cleanup is working on was purged: the cleanup must
  continue from where it was, past a document that no longer exists, and not start over.

The cleanup walks documents in id order, and its progress line names the document it is on. The
test's ids sort into groups, and `ops_trigger.sh`, inside the container, acts at two moments. The
disk is slowed (`rkc-common/io_cap.yml`, as in RKC10) so the cleanup lasts long enough.

| Group (walk order) | ids | What happens to it |
|---|---|---|
| Gone on 6.2 | `rkc15/0-gone62/` | purged on 6.2, before the upgrade |
| Behind | `rkc15/1-behind/` | purged at moment 1: the cleanup already moved them |
| Early | `rkc15/1-early/<collection>/` | written once **after** the cleanup |
| Filler | `rkc15/2-filler/` | 20 × 50,000 revisions, never touched: keeps the cleanup busy |
| In progress | `rkc15/3-inprogress/0` | 200,000 revisions; at moment 2, purged **while** the cleanup is on it, then RavenDB restarts |
| Ahead | `rkc15/4-ahead/` | purged at moment 1, before the cleanup reaches them; 5 written again right away |
| Late | `rkc15/4-late/<collection>/` | written once at moment 1 (not reached yet), and once more after the cleanup |
| Keep | `rkc15/5-keep/` | never touched (control) |

The collections with their own setting, and the revision count each document should have:

| Collection | Setting | On 6.2 | After the write at moment 1 (late) | After the write after the cleanup |
|---|---|---|---|---|
| Plain | the Default: keep 5 | 20 | 21 | 5 |
| Keep10 | keep 10 | 20 | 21 | 10 |
| Capped | keep 3, delete at most 10 per write | 50 | 51 | 41 (early) / 42 (late) |
| AgeShort | no count limit; delete anything older than 1 s | 20 | 21 | 1 |
| AgeGuard | keep 3, but nothing younger than 30 days | 20 | 21 | 21 (early) / 22 (late) |
| Disabled | revisions off; one revision **forced** on 6.2 | 21 | 21 | 21 |

1. **On 6.2: write everything with no limit, then give each collection its setting.** A new
   setting deletes nothing until the next write. Purge the "gone on 6.2" documents. Record every
   revision, and save the change vectors of every document that will be purged (~220k).
   - Expected: every document has its "On 6.2" count; every revision found by change vector.
2. **Upgrade; the script acts at two moments.**
   - Moment 1, the cleanup on the filler: purge Behind and Ahead, write 5 Ahead ids again, write
     every Late document once.
   - Moment 2, the cleanup on the in-progress document: purge it, restart RavenDB, run the
     tombstone cleaner.
   - Expected: every purge returns 204, every write 201. After the restart, the cleanup's first
     line names the in-progress document's place or later (it continued, not started over). A
     missed moment fails as **NOT TESTED** (use lower `pd_io_iops` / `pd_io_mbps` = slower).
3. **After the cleanup, compare with 6.2; then write every Early and Late document once.**
   - Expected: purged documents have no revisions, by id or by any old change vector. Written-again
     documents have only their 3 new revisions. Late documents lost nothing at moment 1. Untouched
     documents unchanged. Documents, revisions and unique attachments changed by exactly what was
     purged and written. One revision tombstone per purged revision, none deleted by the tombstone
     cleaner while the cleanup ran. No orphan revisions. After the write, each document has its
     collection's "after the cleanup" count.
4. **Run the tombstone cleaner, restart again.**
   - Expected: every tombstone deleted; the cleanup doesn't run again; nothing changes; nothing
     purged comes back.

The setting counts are worked out from the code, not yet from a run. If AgeGuard or Disabled fail,
check the expectation (in `RKC15/vars.yml`) first.

## Where the dataset comes from (`-e dataset_source=...`)

These options apply to RKC2 and RKC3. **S3 is optional.** The default (`seed`) writes the dataset on the machine and needs no AWS keys; only `build` and `restore` use S3.

| Value | What happens |
|---|---|
| `seed` | Write the dataset with `scripts/revisions_loader.py` (the default) |
| `build` | Write the dataset, check it, upload a snapshot to S3, then run the test |
| `restore` | Restore that snapshot from S3 instead of writing it (much faster for RKC3) |
| `existing` | RKC3 only: keep the lab as it is and continue from the first load after the upgrade (no teardown) |

- **Snapshot location:** `s3://<bucket>/ravendb-qa/revision-key-cleanup/<dataset>/<6.2 version>/<shape hash>/`. The dataset folder names (`attachments_tombstones`, `large_dataset`) predate the RKC IDs. They are kept so that existing snapshots are still found.
- **Shape hash:** it covers the dataset settings, so a changed `vars.yml` never restores old data.
- **Only `build` and `restore` need** these environment variables: `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION` and `RAVENDB_QA_S3_BUCKET`. They are never written to a file.

## Layout

```
RKC1/ ... RKC15/           one test each (no RKC13 -- dropped: per the dev, two change vectors differing only in the tag never happen):
    run.sh                  start here: builds the lab, then runs rkcN.yml
    rkcN.yml                the test steps (its header says what it checks and why)
    vars.yml                the test's settings; any of them can be changed with -e
    *.yml, *.sh             files only this test uses (RKC4 writes, RKC6 restart / RKC9 fill /
                            RKC15 operations trigger, RKC14 seed54.yml, ...)
run_all.sh                  runs several tests one after another, with a summary
rkc-common/                 shared by the RKC tests
    vars.yml                cleanup log patterns, timeouts, early stop, S3 settings
    run_key_cleanup.yml, wait_cleanup.yml, count_cleanup_lines.yml,
    dataset_points.yml, dataset_restored.yml, wait_parity.yml, ...   shared steps
    remote.sh               runs a test on kaiju (or another host), in tmux
```

## Running on kaiju (the default machine)

`rkc-common/remote.sh` runs a test on kaiju (`kaiju-1@10.0.0.182`) in `tmux` and lets you watch it
from your machine. Run `remote.sh help` to see every command.

```bash
export RKC_SSH_PASS='...'      # optional: else ssh asks for the password once (kept in memory only)
export CERT_DIR=~/selfsignedmaterials   # your lab certs; sync uploads them
scenarios/company-1/rkc-common/remote.sh sync     # upload the working tree to ~/rkc-<you>/rkc-qa and check the machine
scenarios/company-1/rkc-common/remote.sh run RKC8 6.2.20 builds/raven-prNNN.deb
scenarios/company-1/rkc-common/remote.sh status   # / ssh / fetch (into ./rkc-results/)
```

- **Kaiju:** 32 CPUs, 187 GB RAM, 1.3 TB free disk.
- **Its own folder:** everything goes under `~/rkc-<your username>` on kaiju (`RKC_HOME=<name>` for another): the tree, your uploaded certs, collections, dataset snapshots, `results/` (logs, reports, graphs and `index.html` of every `run all`). Kaiju's other clones are left alone.
- **Run `sync` again** after changing anything locally; `run` refuses a `run.sh` that differs from the local one.
- **The lab is torn down first:** `run.sh` removes the Docker lab (1a, 1b, ...) before it starts. `sync` lists the containers that are there, so check that nobody else is using them.
- **Another machine:** `RKC_HOST=<user>@<host> remote.sh ...`.

## Watching the cleanup

The cleanup reports its progress only in the server log:

```bash
docker exec 1a sh -c 'tail -F /var/log/ravendb/logs/* | grep --line-buffered "Revisions key cleanup"'
```

RKC3 also writes progress and an ETA every 15 min to `/tmp/rkc-cleanup-eta-<db>.log`.

**Schema upgrade.** A database created on 6.2 also goes through RavenDB's storage schema
upgrade when it first loads. This is separate from the cleanup, and the database is offline
until it ends. On the laptop it took **16 h** for the old RKC3 dataset, mostly converting its
10M attachment entries.

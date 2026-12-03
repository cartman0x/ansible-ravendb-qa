#!/bin/sh
# scenarios/company-1/RKC15/ops_trigger.sh -- runs INSIDE the node's container (rkc15.yml copies it in
# and starts it before the database loads on the new build).
#
# The key cleanup walks documents in id order, and each progress line names the document it is on
# ("..., document 'rkc15/2-filler/3', ...").  The test's ids sort into groups, so the LATEST progress
# line says which groups the cleanup has passed.  In order:
#
#   moment1  -- the cleanup is on a FILLER doc: delete every BEHIND doc (already moved to the new keys)
#               and every AHEAD doc (still under the 6.2 keys); write the RECREATE ids again
#               (RECREATE_REVS times each); write every LATE doc once, with its own collection.
#   moment2  -- the cleanup is on the IN-PROGRESS doc: delete it, then restart RavenDB (graceful), wait
#               for it and for the database to load.
#   cleaner  -- run the tombstone cleaner, and say whether the key cleanup was done by then (read AFTER
#               the run: no "is done" line then = it was surely not done during it).
#   resume   -- the cleanup's first line after the restart (rkc15.yml checks it continued, not started over).
#
# A moment already passed (a later document, the tombstone step, "is done") is MISSED and the script
# stops: the test reports it as not tested instead of passing.
#
# Output, one key=value line per event:
#   CASE name=moment1|moment2 outcome=HIT|MISSED|TIMEOUT step=<step> doc=<doc> at=<time> [reason=..]
#   DEL id=<id> http=<code>        PUT id=<id> n=<n> http=<code>        WRITE id=<id> http=<code>
#   RESTART at=<time> up_at=<time> loaded=<http>
#   CLEANER http=<code> done_after=<0|1> result=<json>
#   RESUME outcome=FIRST_LINE|DONE|TIMEOUT step=<step> doc=<doc>
#   ALL_DONE
#
# Usage: ops_trigger.sh <db> <log_dir> <timeout_secs> <filler_prefix> <inprogress_id> <behind_ids,>
#                       <ahead_ids,> <recreate_ids,> <recreate_revs> <purge_collection> <late id|coll,...>

set -u
DB=$1; LOGS=$2; DEADLINE=$(( $(date +%s) + $3 )); FILLER=$4; INPROGRESS=$5
BEHIND=$6; AHEAD=$7; RECREATE=$8; RECREATE_REVS=$9; PURGE_COLL=${10}; LATE=${11}

URL=https://localhost:443
curl_() { curl -sS -k --max-time 60 --cert /etc/ravendb/security/server.pem \
               --key /etc/ravendb/security/server.key "$@"; }
# Every cleanup line of this db, in time order.  -i: the error line says "revisions key cleanup".
lines() { grep -rhiF -- "revisions key cleanup" "$LOGS" 2>/dev/null | grep -F "|$DB|" | LC_ALL=C sort; }
now() { date -u "+%Y-%m-%dT%H:%M:%S.%N" | cut -c1-23; }
late() { [ "$(date +%s)" -ge "$DEADLINE" ]; }
after() { LC_ALL=C awk -v a="$1" -v b="$2" 'BEGIN { exit !(a > b) }'; }   # is $1 sorted after $2?
step_of() { sed -n 's/.*progress: step \([A-Za-z]*\),.*/\1/p'; }
doc_of() { sed -n "s/.*, document '\([^']*\)', rows.*/\1/p"; }

# Sets STEP and DOC from the latest progress line of the lines after the first $1; END=done|error.
read_state() {
  all=$(lines | tail -n +$(( ${1:-0} + 1 )))
  END=""
  echo "$all" | grep -qiF "error occurred in the revisions key cleanup" && END=error
  echo "$all" | grep -qF "Revisions key cleanup is done" && END=done
  last=$(echo "$all" | grep -F "Revisions key cleanup progress" | tail -1)
  STEP=$(echo "$last" | step_of); DOC=$(echo "$last" | doc_of)
}

# wait_for <case> <match>: <match> is an id prefix (ends with /) or an exact id.
wait_for() {
  name=$1; match=$2
  while :; do
    if late; then echo "CASE name=$name outcome=TIMEOUT step=${STEP:-} doc=${DOC:-} at=$(now)"; exit 0; fi
    read_state 0
    if [ -n "$END" ]; then echo "CASE name=$name outcome=MISSED step=$STEP doc=$DOC at=$(now) reason=cleanup_$END"; exit 0; fi
    if [ "$STEP" = RevisionsTombstones ]; then echo "CASE name=$name outcome=MISSED step=$STEP doc=$DOC at=$(now) reason=past_documents"; exit 0; fi
    if [ -n "$DOC" ]; then
      case $match in
        */) case $DOC in "$match"*) echo "CASE name=$name outcome=HIT step=$STEP doc=$DOC at=$(now)"; return ;; esac ;;
        *)  [ "$DOC" = "$match" ] && { echo "CASE name=$name outcome=HIT step=$STEP doc=$DOC at=$(now)"; return; } ;;
      esac
      if after "$DOC" "$match"; then echo "CASE name=$name outcome=MISSED step=$STEP doc=$DOC at=$(now) reason=past_it"; exit 0; fi
    fi
    sleep 0.1
  done
}

del() { echo "DEL id=$1 http=$(curl_ -o /dev/null -w '%{http_code}' -X DELETE "$URL/databases/$DB/docs?id=$1" || echo ERR)"; }
put() {   # put <id> <collection> <v>
  curl_ -o /dev/null -w '%{http_code}' -X PUT -H 'Content-Type: application/json' \
        -d "{\"v\": \"$3\", \"@metadata\": {\"@collection\": \"$2\"}}" "$URL/databases/$DB/docs?id=$1" || echo ERR
}

# ----- moment 1: the cleanup is on a filler doc -------------------------------------------------------
wait_for moment1 "$FILLER"
for id in $(echo "$BEHIND,$AHEAD" | tr ',' ' '); do del "$id"; done
for id in $(echo "$RECREATE" | tr ',' ' '); do
  n=1
  while [ "$n" -le "$RECREATE_REVS" ]; do echo "PUT id=$id n=$n http=$(put "$id" "$PURGE_COLL" "recreated-$n")"; n=$((n + 1)); done
done
for pair in $(echo "$LATE" | tr ',' ' '); do
  id=${pair%%|*}; coll=${pair#*|}
  echo "WRITE id=$id http=$(put "$id" "$coll" during-cleanup)"
done

# ----- moment 2: the cleanup is on the in-progress doc: delete it, restart RavenDB --------------------
wait_for moment2 "$INPROGRESS"
del "$INPROGRESS"
restart_at=$(now)
systemctl restart ravendb
until curl_ -o /dev/null "$URL/build/version" 2>/dev/null; do
  if late; then echo "RESTART at=$restart_at up_at= loaded=TIMEOUT"; exit 0; fi
  sleep 0.5
done
up_at=$(now)
skip=$(lines | wc -l)      # the server is up, the db not loaded yet: every line so far is the old process's
loaded=000
until [ "$loaded" = 200 ]; do
  if late; then break; fi
  loaded=$(curl_ -o /dev/null -w '%{http_code}' "$URL/databases/$DB/stats" 2>/dev/null) || loaded=ERR
  [ "$loaded" = 200 ] || sleep 1
done
echo "RESTART at=$restart_at up_at=$up_at loaded=$loaded"

# ----- the tombstone cleaner, while the key cleanup is (most likely) still running -------------------
res=$(curl_ -w ' http=%{http_code}' -X POST "$URL/databases/$DB/admin/tombstones/cleanup") || res="ERR http=ERR"
read_state 0
echo "CLEANER http=${res##* http=} done_after=$([ "$END" = done ] && echo 1 || echo 0) result=${res% http=*}"

# ----- resume: the first cleanup line of the new process ----------------------------------------------
while :; do
  if late; then echo "RESUME outcome=TIMEOUT step= doc="; break; fi
  new=$(lines | tail -n +$((skip + 1)))
  first=$(echo "$new" | grep -F "Revisions key cleanup progress" | head -1)
  if [ -n "$first" ]; then echo "RESUME outcome=FIRST_LINE step=$(echo "$first" | step_of) doc=$(echo "$first" | doc_of)"; break; fi
  if echo "$new" | grep -qF "Revisions key cleanup is done"; then echo "RESUME outcome=DONE step= doc="; break; fi
  sleep 0.2
done
echo "ALL_DONE"

#!/usr/bin/env bash
# writer.sh -- keep writing documents until killed, so every incremental slot has changes to back up
# (RavenDB skips an incremental when nothing changed since the last backup).
#
# Usage: writer.sh <db_url> <id_prefix> <interval_secs> <client_pem|-> <ca_crt|->
#   db_url  e.g. https://1a.ravendb.test/databases/db1   ("-" for the certs on plain http)
# Writes <id_prefix>/<n> every <interval_secs>; one line per write to stdout.  Exits 1 after 10
# failed writes in a row.
set -u
DB_URL="$1"; PREFIX="$2"; INTERVAL="$3"; PEM="$4"; CA="$5"
CURL=(curl -sS -o /dev/null -w '%{http_code}' --max-time 30 -X PUT -H 'Content-Type: application/json')
[ "$PEM" != "-" ] && CURL+=(--cert "$PEM")
[ "$CA" != "-" ] && CURL+=(--cacert "$CA")

trap 'echo "$(date -u +%FT%TZ) stopped after n=$n"; exit 0' TERM INT
n=0; fails=0
while true; do
  now=$(date -u +%FT%TZ)
  code=$("${CURL[@]}" --data "{\"n\": $n, \"at\": \"$now\", \"@metadata\": {\"@collection\": \"BackupLoad\"}}" \
         "$DB_URL/docs?id=$PREFIX/$n" 2>&1)
  if [ "$code" = "201" ]; then
    echo "$now ok n=$n"; fails=0; n=$((n + 1))
  else
    fails=$((fails + 1)); echo "$now FAIL n=$n http=$code (fails in a row: $fails)"
    [ "$fails" -ge 10 ] && { echo "$now giving up"; exit 1; }
  fi
  sleep "$INTERVAL" & wait $!
done

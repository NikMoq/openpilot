#!/usr/bin/env bash
# Runs mapd with the OSM download route (proxy variables from diagd's osm.env) and restarts it when the route
# changes: mapd reads the proxy only at start, and diagd writes the route a minute after boot, when mapd already runs.
#   bash run_mapd.sh <osm.env> <mapd binary> [check seconds]
# mapd exiting on its own ends this script with its code, as before (the manager does not restart it).
ENV_FILE="$1"
MAPD="$2"
CHECK_S="${3:-10}"

route() { local text=""; [ -r "$ENV_FILE" ] && IFS= read -r -d '' text < "$ENV_FILE"; printf '%s' "$text"; }

pid=""
trap '[ -n "$pid" ] && kill -TERM "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; exit 0' INT TERM

while :; do
  current="$(route)"
  (set -a; [ -r "$ENV_FILE" ] && . "$ENV_FILE"; set +a; exec "$MAPD" > /dev/null 2>&1) &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    sleep "$CHECK_S" & wait $!
    [ "$(route)" != "$current" ] && break
  done
  if ! kill -0 "$pid" 2>/dev/null; then
    wait "$pid"
    exit $?
  fi
  kill -TERM "$pid" 2>/dev/null
  wait "$pid" 2>/dev/null
done

#!/usr/bin/env bash
# Runs mapd with the OSM download route (proxy variables from diagd's osm.env) and restarts it when the route
# changes: mapd reads the proxy only at start, and diagd writes the route a minute after boot, when mapd already runs.
# A map download cut by such a restart is asked again (the same flag as the «Update» button in the OSM settings).
#   bash run_mapd.sh <osm.env> <mapd binary> [check seconds]      (PARAMS_DIR: openpilot params, /data/params/d)
# mapd exiting on its own ends this script with its code, as before (the manager does not restart it).
ENV_FILE="$1"
MAPD="$2"
CHECK_S="${3:-10}"
PARAMS_DIR="${PARAMS_DIR:-/data/params/d}"

route() { local text=""; [ -r "$ENV_FILE" ] && IFS= read -r -d '' text < "$ENV_FILE"; printf '%s' "$text"; }

download_unfinished() {  # a download is running: progress below total, updated in the last DOWNLOAD_FRESH_S
  local file="$PARAMS_DIR/OSMDownloadProgress" text="" changed now
  [ -r "$file" ] || return 1
  changed="$(stat -c %Y "$file" 2>/dev/null)" || return 1
  printf -v now '%(%s)T' -1
  [ $((now - changed)) -le "${DOWNLOAD_FRESH_S:-120}" ] || return 1
  IFS= read -r -d '' text < "$file"
  [[ "$text" =~ \"total_files\":\ *([0-9]+) ]] || return 1
  local total="${BASH_REMATCH[1]}"
  [[ "$text" =~ \"downloaded_files\":\ *([0-9]+) ]] || return 1
  [ "$total" -gt 0 ] && [ "${BASH_REMATCH[1]}" -lt "$total" ]
}

ask_download() {
  local tmp="$PARAMS_DIR/.OsmDbUpdatesCheck.run_mapd"
  printf 1 > "$tmp" && mv -f "$tmp" "$PARAMS_DIR/OsmDbUpdatesCheck"
}

pid=""
resume=0
trap '[ -n "$pid" ] && kill -TERM "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; exit 0' INT TERM

while :; do
  current="$(route)"
  (set -a; [ -r "$ENV_FILE" ] && . "$ENV_FILE"; set +a; exec "$MAPD" > /dev/null 2>&1) &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    sleep "$CHECK_S" & wait $!
    if [ "$resume" = 1 ] && kill -0 "$pid" 2>/dev/null; then  # mapd had a moment to start
      ask_download
      resume=0
    fi
    [ "$(route)" != "$current" ] && break
  done
  if ! kill -0 "$pid" 2>/dev/null; then
    wait "$pid"
    exit $?
  fi
  download_unfinished && resume=1
  kill -TERM "$pid" 2>/dev/null
  wait "$pid" 2>/dev/null
done

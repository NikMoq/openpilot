#!/bin/sh
# Add one more car to the log server (run as root on the server; installed as /usr/local/sbin/comma-log-add-device):
#   comma-log-add-device <name> "ssh-ed25519 AAAA... comma-logpush"
# <name>: a-z 0-9 _ - (up to 32), e.g. caddy2. The key is the car's /data/diag/private/logpush_ed25519.pub
# (logpushd.py install-key on that comma makes it and prints it).
# The car's files then go to /srv/comma-logs/<name>; the first car keeps /srv/comma-logs/device.
set -eu
NAME="${1:-}"
KEY="${2:-}"
USER_NAME=commalogs
BASE=/srv/comma-logs
DEVICES=/etc/comma-logs/devices
AUTH="$(getent passwd "$USER_NAME" | cut -d: -f6)/.ssh/authorized_keys"
CONF=/etc/ssh/sshd_config.d/comma-logs.conf

echo "$NAME" | grep -Eqx '[a-z0-9][a-z0-9_-]{0,31}' || { echo "bad name: $NAME" >&2; exit 2; }
[ "$NAME" != device ] || { echo "'device' is the first car's folder" >&2; exit 2; }
set -- $KEY
TYPE="${1:-}"; B64="${2:-}"
[ "$TYPE" = ssh-ed25519 ] && echo "$B64" | grep -Eqx '[A-Za-z0-9+/]{60,}={0,2}' || { echo "bad key" >&2; exit 2; }

mkdir -p "$(dirname "$DEVICES")"
touch "$DEVICES"
if grep -q " $B64\$" "$DEVICES"; then
  echo "key already listed: $(grep " $B64\$" "$DEVICES" | cut -d' ' -f1)"
else
  grep -q "^$NAME " "$DEVICES" && { echo "name already used: $NAME" >&2; exit 2; }
  echo "$NAME $TYPE $B64" >> "$DEVICES"
fi
chmod 644 "$DEVICES"

grep -q " $B64 " "$AUTH" 2>/dev/null || \
  echo "restrict,command=\"/usr/local/bin/comma-log-receive\" $TYPE $B64 comma-$NAME" >> "$AUTH"
chown "$USER_NAME:$USER_NAME" "$AUTH"
chmod 600 "$AUTH"

install -d -o "$USER_NAME" -g "$USER_NAME" -m 755 "$BASE/$NAME"

if ! grep -q '^ *ExposeAuthInfo yes' "$CONF"; then
  sed -i 's#^\( *\)ForceCommand .*#&\n\1ExposeAuthInfo yes#' "$CONF"
  sshd -t
  systemctl reload ssh 2>/dev/null || systemctl reload sshd
fi
echo "OK: $NAME -> $BASE/$NAME"

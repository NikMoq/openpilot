#!/bin/sh
# End-to-end: real OpenSSH relay (configured by setup_relay.sh) + device sshd reading keys from
# /data/params/d/GithubSshKeys (as on AGNOS) + diagd in always-on mode + "home" login through the relay
# + guarded update/rollback with real git.
# Disposable container only (installs packages, creates users). From the repo root on Windows/Git Bash:
#   docker run --rm --mount "type=bind,source=<repo>,target=/cam,readonly" pq35-cam-python-checks:local \
#     sh -c "sh /cam/tools/remote_diag/e2e.sh 2>&1"
set -e
DRIVER_PY=/cam/tools/remote_diag/e2e_driver.py
RELAY_SH=/cam/tools/remote_diag/setup_relay.sh
apt-get update -qq >/dev/null && apt-get install -y -qq openssh-server openssh-client git iproute2 >/dev/null
mkdir -p /run/sshd /data/params/d
useradd -m -s /bin/bash comma; passwd -d comma >/dev/null
ssh-keygen -A >/dev/null

echo "--- relay: setup_relay.sh init"
NO_RESTART=1 bash "$RELAY_SH" init | sed 's/^/  /'
cat > /etc/relay_sshd <<EOF
Port 2222
ListenAddress 127.0.0.1
HostKey /etc/ssh/ssh_host_ed25519_key
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
AllowUsers tunnel
PidFile /run/relay.pid
EOF
ssh-keygen -q -t ed25519 -N "" -f /etc/device_host_key
cat > /etc/device_sshd <<EOF
Port 2200
ListenAddress 127.0.0.1
HostKey /etc/device_host_key
AuthorizedKeysFile /data/params/d/GithubSshKeys
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
AllowUsers comma
PidFile /run/device.pid
EOF
/usr/sbin/sshd -f /etc/relay_sshd -E /tmp/relay_sshd.log
/usr/sbin/sshd -f /etc/device_sshd -E /tmp/device_sshd.log
fail() { echo "FAIL: $*"; echo "--- listening:"; ss -ltnp | sed 's/users:.*//'; echo "--- config:"; cat /tmp/diag/config.json; echo "--- relay sshd log:"; tail -n 15 /tmp/relay_sshd.log; echo "--- device sshd log:"; tail -n 15 /tmp/device_sshd.log; exit 1; }

# Home PC key (setup_home.ps1 equivalent)
ssh-keygen -q -t ed25519 -N "" -C home-comma-diag -f /root/home_key
HOME_PUB=$(cat /root/home_key.pub)
HOSTKEY_LINE="127.0.0.1 $(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)"   # ssh-keyscan style

export DIAG_ROOT=/tmp/diag DIAG_PARAMS_DIR=/data/params/d DIAG_OPENPILOT_DIR=/tmp/op
cd /cam
echo "--- device: diagctl setup (dead relay first, real relay added, always-on, home key)"
python3 "$DRIVER_PY" diagctl setup --host 127.0.0.1 --port 2999 --name dead --host-key "$HOSTKEY_LINE" --remote-port 22001 \
  --local-port 2200 | sed 's/^/  /'
python3 "$DRIVER_PY" diagctl setup --add --host 127.0.0.1 --port 2222 --name relay --host-key "$HOSTKEY_LINE" \
  --remote-port 22001 --always-on --home-key "$HOME_PUB" > /tmp/setup.out
sed 's/^/  /' /tmp/setup.out | cut -c1-120
chmod 755 /data /data/params /data/params/d
DEVICE_PUB=$(cat /tmp/diag/private/id_ed25519.pub)
bash "$RELAY_SH" add-device "$DEVICE_PUB" 22001
bash "$RELAY_SH" add-home "$HOME_PUB" 22001

echo "--- diagd (always-on, no session) for ~22 s"
python3 "$DRIVER_PY" diagd &
DRIVER=$!
sleep 14
JUMP="ssh -i /root/home_key -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o BatchMode=yes -o LogLevel=ERROR -W %h:%p tunnel@127.0.0.1"
SSH_CAR="ssh -i /root/home_key -p 22001 -o ProxyCommand=\"$JUMP\" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o BatchMode=yes -o LogLevel=ERROR comma@127.0.0.1"
echo "--- home -> relay -> device (key from GithubSshKeys):"
eval "$SSH_CAR 'echo JUMP_OK \$(whoami)@device'" || fail "home login through relay"
echo "--- owner jump key must not reach other ports:"
JUMP_BAD="ssh -i /root/home_key -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o BatchMode=yes -o LogLevel=ERROR -W 127.0.0.1:2200 tunnel@127.0.0.1"
if timeout 10 ssh -i /root/home_key -o ProxyCommand="$JUMP_BAD" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
     -o BatchMode=yes -o LogLevel=ERROR comma@device 'echo LEAK' 2>/dev/null | grep -q LEAK; then
  echo "FAIL: jump to other port allowed"; exit 1
else echo "OK: other ports refused"; fi
echo "--- device key must not get a shell or other listen ports on the relay:"
if ssh -i /tmp/diag/private/id_ed25519 -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
     -o BatchMode=yes -o LogLevel=ERROR tunnel@127.0.0.1 'echo SHELL_OPEN' 2>/dev/null | grep -q SHELL_OPEN; then
  echo "FAIL: shell allowed"; exit 1
fi
if timeout 8 ssh -i /tmp/diag/private/id_ed25519 -p 2222 -N -o ExitOnForwardFailure=yes -o StrictHostKeyChecking=no \
     -o UserKnownHostsFile=/dev/null -o BatchMode=yes -o LogLevel=ERROR -R 127.0.0.1:23000:127.0.0.1:2200 tunnel@127.0.0.1 2>/dev/null; then
  echo "FAIL: foreign port allowed"; exit 1
fi
echo "OK: no shell, no foreign ports"
wait $DRIVER

echo "--- guarded update/rollback with real git"
python3 "$DRIVER_PY" gitlab
echo "--- relay status:"; bash "$RELAY_SH" status | cut -c1-100
echo "--- audit:"; cut -c1-110 /tmp/diag/audit.jsonl

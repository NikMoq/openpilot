#!/bin/sh
# Real-handshake check of every obfuscating transport + download bridge (disposable container only).
#   docker run --rm --mount "type=bind,source=<repo>,target=/cam,readonly" \
#     --mount "type=bind,source=<dir with x86_64 xray+hysteria>,target=/bin_src,readonly" \
#     pq35-cam-python-checks:local sh -c "sh /cam/tools/remote_diag/e2e_transports.sh 2>&1"
# Server side is configured only through setup_relay.sh (init, install-xray, install-hysteria, export);
# the device only through "diagctl setup --import". Needs internet for the bridge egress check.
set -e
DRIVER_PY=/cam/tools/remote_diag/e2e_driver.py
RELAY_SH=/cam/tools/remote_diag/setup_relay.sh
apt-get update -qq >/dev/null && apt-get install -y -qq openssh-server openssh-client git iproute2 openssl curl qrencode >/dev/null
mkdir -p /run/sshd /data/params/d /opt/bin
cp /bin_src/xray /bin_src/hysteria /opt/bin/ && chmod 755 /opt/bin/*
useradd -m -s /bin/bash comma; passwd -d comma >/dev/null
ssh-keygen -A >/dev/null

# Reality "dest": a local TLS 1.3 site standing in for www.microsoft.com
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -days 2 -nodes -subj "/CN=dest.test" \
  -keyout /tmp/dest_key.pem -out /tmp/dest_cert.pem >/dev/null 2>&1
python3 - <<'EOF' &
import http.server, socketserver, ssl
# Reality contacts its "dest" for every handshake: it must be concurrent (threaded) and offer ALPN like a real site.
class Server(socketserver.ThreadingMixIn, http.server.HTTPServer): pass
server = Server(("127.0.0.1", 9443), http.server.SimpleHTTPRequestHandler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.minimum_version = ssl.TLSVersion.TLSv1_3
context.load_cert_chain("/tmp/dest_cert.pem", "/tmp/dest_key.pem")
context.set_alpn_protocols(["h2", "http/1.1"])
server.socket = context.wrap_socket(server.socket, server_side=True)
server.serve_forever()
EOF

export NO_RESTART=1 NO_SYSTEMD=1 XRAY_LOCAL=/opt/bin/xray HYSTERIA_LOCAL=/opt/bin/hysteria
echo "--- server: setup_relay.sh init / install-xray / install-hysteria"
bash "$RELAY_SH" init >/dev/null
bash "$RELAY_SH" install-xray --reality-sni dest.test --reality-dest 127.0.0.1:9443 | sed 's/^/  /'
bash "$RELAY_SH" install-hysteria --sni hy.test | sed 's/^/  /'
cat > /etc/relay_sshd <<EOF
Port 22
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
/usr/local/bin/xray run -c /etc/comma-diag/xray.json > /tmp/xray_server.log 2>&1 &
/usr/local/bin/hysteria server --disable-update-check -c /etc/comma-diag/hysteria.json > /tmp/hysteria_server.log 2>&1 &
sleep 2

BLOB=$(bash "$RELAY_SH" export --name vps)
echo "--- export: ${#BLOB} chars"
echo "--- export --qr: real server export -> compact QR -> driver-camera frame -> same relays as the text line"
bash "$RELAY_SH" export --name vps --qr --qr-png /tmp/export-qr.png > /tmp/export-qr.txt 2>/tmp/export-qr.err
[ "$(stat -c %a /tmp/export-qr.png)" = 600 ] && grep -q "QR:" /tmp/export-qr.err && [ -s /tmp/export-qr.txt ] \
  || { echo "export --qr failed"; cat /tmp/export-qr.err; exit 1; }
(cd /cam/tools/tests && BLOB="$BLOB" python3 - <<'EOF'
import os
import test_remote_diag  # noqa: F401 -- module stubs
from diag_qr_synth import qr_matrix, render
from openpilot.sunnypilot.diag import diagctl, qrdecode, qrformat
blob = os.environ["BLOB"]
packed = qrformat.encode_export_line(blob)
frame = render(qr_matrix(packed, "M"))
found = qrdecode.decode(frame, lenses=(qrdecode.driver_camera_lens(1928, 1208), None))
assert found == [packed], "camera frame not decoded"
assert diagctl.relays_from_import(diagctl.export_line_from_qr(found[0]), 22001) == diagctl.relays_from_import(blob, 22001)
print(f"  compact {len(packed)} bytes (text {len(blob)} chars); decoded from a fisheye frame; relays identical")
EOF
)
ssh-keygen -q -t ed25519 -N "" -C home-comma-diag -f /root/home_key
export DIAG_ROOT=/tmp/diag DIAG_PARAMS_DIR=/data/params/d DIAG_OPENPILOT_DIR=/tmp/op DIAG_BIN_DIR=/opt/bin
cd /cam
echo "--- device: diagctl setup --import"
python3 "$DRIVER_PY" diagctl setup --import "$BLOB" --local-port 2200 --always-on --home-key "$(cat /root/home_key.pub)" \
  | grep -E '^\s+vps-|серверов' | sed 's/^/  /'
chmod 755 /data /data/params /data/params/d
bash "$RELAY_SH" add-device "$(cat /tmp/diag/private/id_ed25519.pub)" 22001 >/dev/null
git init -q /tmp/op

echo "--- each transport: tunnel up, then home login through the relay port"
python3 "$DRIVER_PY" transports || { echo "--- xray server log:"; tail -n 20 /tmp/xray_server.log;
  echo "--- hysteria server log:"; tail -n 20 /tmp/hysteria_server.log; echo "--- relay sshd:"; tail -n 10 /tmp/relay_sshd.log; exit 1; }

echo "--- download bridge (egress) through Reality and Hysteria2"
python3 "$DRIVER_PY" egress

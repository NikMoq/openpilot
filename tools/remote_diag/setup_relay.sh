#!/usr/bin/env bash
# Relay (VPS) setup for the comma remote diagnostics channel. Run as root on Ubuntu/Debian.
#
#   sudo bash setup_relay.sh init [--port443]          # user "tunnel", optional sshd on 443, prints host key
#   sudo bash setup_relay.sh add-device "<pubkey>" [remote_port]   # key printed by: diagctl setup
#   sudo bash setup_relay.sh add-home   "<pubkey>" [remote_port]   # key printed by: setup_home.ps1
#   sudo bash setup_relay.sh status
#   sudo bash setup_relay.sh install-xray [--reality-sni www.microsoft.com] [--reality-port 443] [--domain cdn.example.com]
#   sudo bash setup_relay.sh install-hysteria [--port 443] [--sni update.microsoft.com]
#   sudo bash setup_relay.sh export [--name vps1]    # one line for: diagctl setup --import <line>
#
# Device key: may only listen on 127.0.0.1:<remote_port> (no shell, no other ports).
# Home key: may only open 127.0.0.1:<remote_port> (ssh -J jump; no shell).
# Transports (Xray/Hysteria2) accept only authenticated clients and only reach this
# server's sshd (127.0.0.1:22) or public hosts on ports 80/443 (device downloads via the
# bridge); private networks are always refused.
# Env: TUNNEL_USER (default tunnel), NO_RESTART=1 (skip sshd restart), NO_SYSTEMD=1 (do not
#      install services; for tests), XRAY_LOCAL/HYSTERIA_LOCAL (use a local binary).
set -euo pipefail

TUNNEL_USER="${TUNNEL_USER:-tunnel}"
DROPIN=/etc/ssh/sshd_config.d/comma-diag.conf
STATE_DIR=/etc/comma-diag
STATE="$STATE_DIR/state.env"
XRAY_VERSION=v26.11.9
XRAY_SHA_AMD64=b651f7e1d9966ee2c1b1ee1bf8b52c72771824d3065dce96bbc8bcc19ed95f82
XRAY_SHA_ARM64=64ed6858982a7f5eb85d88b811089063bd4f17561f4c8f44e0f1dc8e6f6430be
HYSTERIA_VERSION=v2.13.0
HYSTERIA_SHA_AMD64=907ba8c9693edb104b20582681fb7dc15639d5b64a9cbb616a7b539190a86691
HYSTERIA_SHA_ARM64=a68a61a84452ca250ce0368202521965ca9cc9d801a404f1dc9008ac6cf677a7
PRIVATE_NETS="10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.168.0.0/16 ::1/128 fc00::/7 fe80::/10"

die() { echo "Ошибка: $*" >&2; exit 1; }
need_root() { [ "$(id -u)" -eq 0 ] || die "запустите через sudo"; }

home_dir() { getent passwd "$TUNNEL_USER" | cut -d: -f6; }
keys_file() { echo "$(home_dir)/.ssh/authorized_keys"; }

valid_key() {
  [[ "$1" =~ ^(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa)\ [A-Za-z0-9+/]{40,1024}={0,3}(\ [^[:cntrl:]]{0,100})?$ ]]
}

valid_port() { [[ "$1" =~ ^[0-9]{1,5}$ ]] && [ "$1" -ge 1024 ] && [ "$1" -le 65535 ]; }

restart_sshd() {
  [ "${NO_RESTART:-0}" = "1" ] && return 0
  sshd -t || die "конфигурация sshd неверна, изменения не применены"
  if command -v systemctl >/dev/null && systemctl is-active --quiet ssh.socket; then
    systemctl daemon-reload            # Ubuntu 24.04: ports come from sshd_config via the socket generator
    systemctl restart ssh.socket
  elif command -v systemctl >/dev/null; then
    systemctl restart ssh 2>/dev/null || systemctl restart sshd
  else
    service ssh restart
  fi
}

put_key() {  # $1 options, $2 key; replaces an older line with the same key material
  local options="$1" key="$2" file material tmp
  file="$(keys_file)"
  material="$(echo "$key" | awk '{print $1" "$2}')"
  install -d -m 700 -o "$TUNNEL_USER" -g "$TUNNEL_USER" "$(dirname "$file")"
  touch "$file"
  tmp="$(mktemp)"
  grep -vF " $material" "$file" > "$tmp" || true
  echo "$options $key" >> "$tmp"
  install -m 600 -o "$TUNNEL_USER" -g "$TUNNEL_USER" "$tmp" "$file"
  rm -f "$tmp"
}

cmd_init() {
  need_root
  if ! id "$TUNNEL_USER" >/dev/null 2>&1; then
    useradd -m -s /usr/sbin/nologin "$TUNNEL_USER"
  fi
  # "*": no password can ever match, yet the account is not "locked" ("!"), which sshd
  # rejects even for key logins when UsePAM is off.
  usermod -p '*' "$TUNNEL_USER"
  install -d -m 700 -o "$TUNNEL_USER" -g "$TUNNEL_USER" "$(home_dir)/.ssh"
  mkdir -p /etc/ssh/sshd_config.d
  grep -q '^Include /etc/ssh/sshd_config.d/\*.conf' /etc/ssh/sshd_config || \
    sed -i '1i Include /etc/ssh/sshd_config.d/*.conf' /etc/ssh/sshd_config
  {
    echo "# comma remote diagnostics relay"
    echo "ClientAliveInterval 30"
    echo "ClientAliveCountMax 3"
    if [ "${1:-}" = "--port443" ]; then
      if ss -ltnp 2>/dev/null | grep -E ':443\s' | grep -vq sshd; then
        echo "Внимание: порт 443 занят другим сервисом, оставляю только 22" >&2
      else
        echo "Port 22"
        echo "Port 443"
      fi
    fi
    echo "Match User $TUNNEL_USER"
    echo "  PasswordAuthentication no"
    echo "  KbdInteractiveAuthentication no"
    echo "  AllowTcpForwarding yes"
    echo "  GatewayPorts no"
    echo "  X11Forwarding no"
    echo "  PermitTTY no"
  } > "$DROPIN"
  if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
    ufw allow 22/tcp >/dev/null
    grep -q '^Port 443' "$DROPIN" && ufw allow 443/tcp >/dev/null
  fi
  restart_sshd
  echo "Готово. Данные для comma (diagctl setup):"
  echo "  --host $(hostname -I 2>/dev/null | awk '{print $1}')  (или ваш домен)"
  grep -q '^Port 443' "$DROPIN" && echo "  --port 443" || echo "  --port 22"
  echo "  --host-key \"$(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)\""
}

cmd_add_device() {
  need_root
  local key="${1:-}" port="${2:-22001}"
  valid_key "$key" || die "нужен публичный ключ OpenSSH в кавычках"
  valid_port "$port" || die "remote_port должен быть 1024..65535"
  id "$TUNNEL_USER" >/dev/null 2>&1 || die "сначала выполните init"
  put_key "restrict,port-forwarding,permitlisten=\"127.0.0.1:$port\",command=\"/bin/false\"" "$key"
  echo "Ключ устройства добавлен (порт $port)"
}

cmd_add_home() {
  need_root
  local key="${1:-}" port="${2:-22001}"
  valid_key "$key" || die "нужен публичный ключ OpenSSH в кавычках"
  valid_port "$port" || die "remote_port должен быть 1024..65535"
  id "$TUNNEL_USER" >/dev/null 2>&1 || die "сначала выполните init"
  put_key "restrict,port-forwarding,permitopen=\"127.0.0.1:$port\"" "$key"
  echo "Домашний ключ добавлен (переход только к порту $port)"
}

cmd_status() {
  need_root
  echo "Пользователь: $TUNNEL_USER"
  [ -f "$(keys_file)" ] && cut -c1-100 "$(keys_file)" || echo "(ключей нет)"
  echo "Слушающие порты устройств на loopback:"
  ss -ltn 2>/dev/null | awk '$4 ~ /^127\.0\.0\.1:2[0-9]{4}$/ {print "  " $4}' || true
}

state_get() { [ -f "$STATE" ] && grep -E "^$1=" "$STATE" | tail -1 | cut -d= -f2- || true; }
state_set() {
  install -d -m 700 "$STATE_DIR"
  touch "$STATE"; chmod 600 "$STATE"
  grep -vE "^$1=" "$STATE" > "$STATE.tmp" || true
  echo "$1=$2" >> "$STATE.tmp"
  mv "$STATE.tmp" "$STATE"; chmod 600 "$STATE"
}

arch_suffix() {
  case "$(uname -m)" in
    x86_64|amd64) echo amd64 ;;
    aarch64|arm64) echo arm64 ;;
    *) die "архитектура $(uname -m) не поддерживается" ;;
  esac
}

fetch_verified() {  # url sha256 target
  local tmp; tmp="$(mktemp)"
  curl -fsSL --retry 3 -o "$tmp" "$1" || die "не удалось скачать $1"
  echo "$2  $tmp" | sha256sum -c --quiet - || die "контрольная сумма не совпала: $1"
  mv "$tmp" "$3"
}

install_xray_binary() {
  if [ -n "${XRAY_LOCAL:-}" ]; then install -m 755 "$XRAY_LOCAL" /usr/local/bin/xray; return; fi
  local arch zip sha tmpdir
  arch="$(arch_suffix)"
  if [ "$arch" = amd64 ]; then zip=Xray-linux-64.zip; sha=$XRAY_SHA_AMD64; else zip=Xray-linux-arm64-v8a.zip; sha=$XRAY_SHA_ARM64; fi
  command -v unzip >/dev/null || { apt-get update -qq && apt-get install -y -qq unzip >/dev/null; }
  tmpdir="$(mktemp -d)"
  fetch_verified "https://github.com/XTLS/Xray-core/releases/download/$XRAY_VERSION/$zip" "$sha" "$tmpdir/x.zip"
  unzip -q -o "$tmpdir/x.zip" xray -d "$tmpdir"
  install -m 755 "$tmpdir/xray" /usr/local/bin/xray
  rm -rf "$tmpdir"
}

install_hysteria_binary() {
  if [ -n "${HYSTERIA_LOCAL:-}" ]; then install -m 755 "$HYSTERIA_LOCAL" /usr/local/bin/hysteria; return; fi
  local arch sha
  arch="$(arch_suffix)"
  if [ "$arch" = amd64 ]; then sha=$HYSTERIA_SHA_AMD64; else sha=$HYSTERIA_SHA_ARM64; fi
  fetch_verified "https://github.com/apernet/hysteria/releases/download/app%2F$HYSTERIA_VERSION/hysteria-linux-$arch" "$sha" /usr/local/bin/hysteria.new
  chmod 755 /usr/local/bin/hysteria.new && mv /usr/local/bin/hysteria.new /usr/local/bin/hysteria
}

port_busy_tcp() { ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE "[:.]$1\$"; }

install_service() {  # name exec
  if [ "${NO_SYSTEMD:-0}" = "1" ] || ! command -v systemctl >/dev/null; then
    echo "  (сервис $1 не установлен: запустите вручную: $2)"; return
  fi
  cat > "/etc/systemd/system/$1.service" <<EOF
[Unit]
Description=comma remote diagnostics transport ($1)
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=$2
Restart=always
RestartSec=5
DynamicUser=yes
AmbientCapabilities=CAP_NET_BIND_SERVICE
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable --now "$1" >/dev/null
  systemctl restart "$1"
}

open_firewall() {
  command -v ufw >/dev/null && ufw status | grep -q "Status: active" || return 0
  for rule in "$@"; do ufw allow "$rule" >/dev/null; done
}

xray_private_ips_json() {
  local first=1 net
  for net in $PRIVATE_NETS; do
    [ $first = 1 ] && first=0 || printf ','
    printf '"%s"' "$net"
  done
}

cmd_install_xray() {
  need_root
  local sni="www.microsoft.com" rport=443 domain="" dest=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --reality-sni) sni="$2"; shift 2 ;;
      --reality-dest) dest="$2"; shift 2 ;;
      --reality-port) rport="$2"; shift 2 ;;
      --domain) domain="$2"; shift 2 ;;
      *) die "неизвестный параметр $1" ;;
    esac
  done
  [[ "$sni" =~ ^[A-Za-z0-9.-]+$ ]] || die "--reality-sni: имя хоста"
  [[ -z "$domain" || "$domain" =~ ^[A-Za-z0-9.-]+$ ]] || die "--domain: имя хоста"
  dest="${dest:-$sni:443}"
  [[ "$dest" =~ ^[A-Za-z0-9.-]+:[0-9]{1,5}$ ]] || die "--reality-dest: хост:порт"
  if [ "$rport" = 443 ] && port_busy_tcp 443 && ! [ -f "$STATE_DIR/xray.json" ]; then
    echo "Внимание: TCP 443 занят (sshd на 443?) — Reality ставлю на 8443" >&2; rport=8443
  fi
  install_xray_binary
  local uuid priv pub sid ss path_x path_w svc keys
  uuid="$(state_get XRAY_UUID)"; [ -n "$uuid" ] || uuid="$(/usr/local/bin/xray uuid)"
  priv="$(state_get REALITY_PRIVATE)"; pub="$(state_get REALITY_PUBLIC)"
  if [ -z "$priv" ]; then
    keys="$(/usr/local/bin/xray x25519)"
    priv="$(echo "$keys" | awk -F': *' '/^PrivateKey|^Private key/ {print $2; exit}')"
    pub="$(echo "$keys" | awk -F': *' '/PublicKey|^Public key/ {print $2; exit}')"
  fi
  [ -n "$priv" ] && [ -n "$pub" ] || die "не удалось получить ключи Reality"
  sid="$(state_get REALITY_SHORT_ID)"; [ -n "$sid" ] || sid="$(openssl rand -hex 8)"
  ss="$(state_get SS_PASSWORD)"; [ -n "$ss" ] || ss="$(openssl rand -base64 16)"
  path_x="$(state_get XHTTP_PATH)"; [ -n "$path_x" ] || path_x="/$(openssl rand -hex 6)"
  path_w="$(state_get WS_PATH)"; [ -n "$path_w" ] || path_w="/$(openssl rand -hex 6)"
  svc="$(state_get GRPC_SERVICE)"; [ -n "$svc" ] || svc="g$(openssl rand -hex 5)"
  for kv in "XRAY_UUID=$uuid" "REALITY_PRIVATE=$priv" "REALITY_PUBLIC=$pub" "REALITY_SHORT_ID=$sid" "REALITY_SNI=$sni" \
            "REALITY_PORT=$rport" "SS_PASSWORD=$ss" "XHTTP_PATH=$path_x" "WS_PATH=$path_w" "GRPC_SERVICE=$svc" "CDN_DOMAIN=$domain"; do
    state_set "${kv%%=*}" "${kv#*=}"
  done
  cat > "$STATE_DIR/xray.json" <<EOF
{
  "log": {"loglevel": "warning"},
  "inbounds": [
    {"tag": "reality", "listen": "0.0.0.0", "port": $rport, "protocol": "vless",
     "settings": {"clients": [{"id": "$uuid", "flow": "xtls-rprx-vision"}], "decryption": "none"},
     "streamSettings": {"network": "tcp", "security": "reality",
       "realitySettings": {"dest": "$dest", "serverNames": ["$sni"], "privateKey": "$priv", "shortIds": ["$sid"]}}},
    {"tag": "xhttp", "listen": "0.0.0.0", "port": 8080, "protocol": "vless",
     "settings": {"clients": [{"id": "$uuid"}], "decryption": "none"},
     "streamSettings": {"network": "xhttp", "xhttpSettings": {"path": "$path_x", "mode": "auto"}}},
    {"tag": "ws", "listen": "0.0.0.0", "port": 8081, "protocol": "vless",
     "settings": {"clients": [{"id": "$uuid"}], "decryption": "none"},
     "streamSettings": {"network": "ws", "wsSettings": {"path": "$path_w"}}},
    {"tag": "grpc", "listen": "0.0.0.0", "port": 8082, "protocol": "vless",
     "settings": {"clients": [{"id": "$uuid"}], "decryption": "none"},
     "streamSettings": {"network": "grpc", "grpcSettings": {"serviceName": "$svc"}}},
    {"tag": "ss", "listen": "0.0.0.0", "port": 8388, "protocol": "shadowsocks",
     "settings": {"method": "2022-blake3-aes-128-gcm", "password": "$ss", "network": "tcp,udp"}}
  ],
  "outbounds": [{"tag": "block", "protocol": "blackhole"},
    {"tag": "direct", "protocol": "freedom", "settings": {"finalRules": [
      {"action": "allow", "network": "tcp", "port": "22", "ip": ["127.0.0.1/32"]}]}}],
  "routing": {"domainStrategy": "IPOnDemand", "rules": [
    {"type": "field", "ip": ["127.0.0.1"], "port": "22", "outboundTag": "direct"},
    {"type": "field", "ip": [$(xray_private_ips_json)], "outboundTag": "block"},
    {"type": "field", "port": "80,443", "network": "tcp", "outboundTag": "direct"},
    {"type": "field", "network": "tcp,udp", "outboundTag": "block"}
  ]}
}
EOF
  chmod 644 "$STATE_DIR/xray.json"
  /usr/local/bin/xray run -test -c "$STATE_DIR/xray.json" >/dev/null || die "конфигурация Xray неверна"
  install_service comma-diag-xray "/usr/local/bin/xray run -c $STATE_DIR/xray.json"
  open_firewall "$rport/tcp" 8080/tcp 8081/tcp 8082/tcp 8388/tcp 8388/udp
  echo "Xray установлен: Reality :$rport (SNI $sni), XHTTP :8080, WS :8081, gRPC :8082, Shadowsocks-2022 :8388"
  [ -n "$domain" ] && echo "CDN: направьте $domain (прокси CDN, HTTPS) на порты 8080/8081/8082 этого сервера"
  return 0
}

cmd_install_hysteria() {
  need_root
  local port=443 sni="update.microsoft.com"
  while [ $# -gt 0 ]; do
    case "$1" in
      --port) port="$2"; shift 2 ;;
      --sni) sni="$2"; shift 2 ;;
      *) die "неизвестный параметр $1" ;;
    esac
  done
  [[ "$sni" =~ ^[A-Za-z0-9.-]+$ ]] || die "--sni: имя хоста"
  install_hysteria_binary
  local auth obfs pin
  auth="$(state_get HY_AUTH)"; [ -n "$auth" ] || auth="$(openssl rand -hex 24)"
  obfs="$(state_get HY_OBFS)"; [ -n "$obfs" ] || obfs="$(openssl rand -hex 24)"
  if ! [ -f "$STATE_DIR/hy_cert.pem" ]; then
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -days 3650 -nodes -subj "/CN=$sni" \
      -keyout "$STATE_DIR/hy_key.pem" -out "$STATE_DIR/hy_cert.pem" >/dev/null 2>&1
  fi
  chmod 644 "$STATE_DIR/hy_cert.pem" "$STATE_DIR/hy_key.pem"
  pin="$(openssl x509 -in "$STATE_DIR/hy_cert.pem" -outform der | sha256sum | cut -d' ' -f1)"
  for kv in "HY_AUTH=$auth" "HY_OBFS=$obfs" "HY_PORT=$port" "HY_SNI=$sni" "HY_PIN=$pin"; do
    state_set "${kv%%=*}" "${kv#*=}"
  done
  local acl net
  acl='"direct(127.0.0.1/32, tcp/22)"'
  for net in $PRIVATE_NETS; do acl="$acl, \"reject($net)\""; done
  acl="$acl, \"direct(all, tcp/443)\", \"direct(all, tcp/80)\", \"reject(all)\""
  cat > "$STATE_DIR/hysteria.json" <<EOF
{
  "listen": ":$port",
  "tls": {"cert": "$STATE_DIR/hy_cert.pem", "key": "$STATE_DIR/hy_key.pem"},
  "auth": {"type": "password", "password": "$auth"},
  "obfs": {"type": "salamander", "salamander": {"password": "$obfs"}},
  "acl": {"inline": [$acl]},
  "disableUDP": true
}
EOF
  chmod 644 "$STATE_DIR/hysteria.json"
  install_service comma-diag-hysteria "/usr/local/bin/hysteria server --disable-update-check -c $STATE_DIR/hysteria.json"
  open_firewall "$port/udp"
  echo "Hysteria2 установлен: UDP :$port, salamander, сертификат закреплён (sha256 $pin)"
}

cmd_export() {
  need_root
  local name="vps" address port host_key json sep=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --name) name="$2"; shift 2 ;;
      --address) address="$2"; shift 2 ;;
      *) die "неизвестный параметр $1" ;;
    esac
  done
  [[ "$name" =~ ^[A-Za-z0-9_.-]{1,12}$ ]] || die "--name: 1..12 символов"
  address="${address:-$(hostname -I 2>/dev/null | awk '{print $1}')}"
  port=22; grep -q '^Port 443' "$DROPIN" 2>/dev/null && port=443
  host_key="$(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)"
  json="{\"v\":1,\"name\":\"$name\",\"address\":\"$address\",\"user\":\"$TUNNEL_USER\",\"ssh_port\":$port,\"host_key\":\"$host_key\",\"transports\":["
  local uuid; uuid="$(state_get XRAY_UUID)"
  if [ -n "$uuid" ]; then
    local cdn; cdn="$(state_get CDN_DOMAIN)"
    json="$json{\"protocol\":\"vless-reality\",\"address\":\"$address\",\"port\":$(state_get REALITY_PORT),\"uuid\":\"$uuid\",\"sni\":\"$(state_get REALITY_SNI)\",\"public_key\":\"$(state_get REALITY_PUBLIC)\",\"short_id\":\"$(state_get REALITY_SHORT_ID)\"}"
    json="$json,{\"protocol\":\"vless-xhttp\",\"address\":\"$address\",\"port\":8080,\"uuid\":\"$uuid\",\"path\":\"$(state_get XHTTP_PATH)\",\"tls\":false}"
    json="$json,{\"protocol\":\"vless-grpc\",\"address\":\"$address\",\"port\":8082,\"uuid\":\"$uuid\",\"service\":\"$(state_get GRPC_SERVICE)\",\"tls\":false}"
    json="$json,{\"protocol\":\"vless-ws\",\"address\":\"$address\",\"port\":8081,\"uuid\":\"$uuid\",\"path\":\"$(state_get WS_PATH)\",\"tls\":false}"
    json="$json,{\"protocol\":\"shadowsocks\",\"address\":\"$address\",\"port\":8388,\"method\":\"2022-blake3-aes-128-gcm\",\"password\":\"$(state_get SS_PASSWORD)\"}"
    if [ -n "$cdn" ]; then
      json="$json,{\"protocol\":\"vless-xhttp\",\"cdn\":true,\"address\":\"$cdn\",\"port\":443,\"uuid\":\"$uuid\",\"path\":\"$(state_get XHTTP_PATH)\",\"tls\":true,\"host\":\"$cdn\"}"
      json="$json,{\"protocol\":\"vless-grpc\",\"cdn\":true,\"address\":\"$cdn\",\"port\":443,\"uuid\":\"$uuid\",\"service\":\"$(state_get GRPC_SERVICE)\",\"tls\":true,\"host\":\"$cdn\"}"
      json="$json,{\"protocol\":\"vless-ws\",\"cdn\":true,\"address\":\"$cdn\",\"port\":443,\"uuid\":\"$uuid\",\"path\":\"$(state_get WS_PATH)\",\"tls\":true,\"host\":\"$cdn\"}"
    fi
    sep=","
  fi
  if [ -n "$(state_get HY_AUTH)" ]; then
    json="$json$sep{\"protocol\":\"hysteria2\",\"address\":\"$address\",\"port\":$(state_get HY_PORT),\"auth\":\"$(state_get HY_AUTH)\",\"obfs\":\"$(state_get HY_OBFS)\",\"sni\":\"$(state_get HY_SNI)\",\"pin_sha256\":\"$(state_get HY_PIN)\"}"
  fi
  json="$json]}"
  echo "$json" | base64 -w0
  echo
}

case "${1:-}" in
  init) shift; cmd_init "$@" ;;
  add-device) shift; cmd_add_device "$@" ;;
  add-home) shift; cmd_add_home "$@" ;;
  status) cmd_status ;;
  install-xray) shift; cmd_install_xray "$@" ;;
  install-hysteria) shift; cmd_install_hysteria "$@" ;;
  export) shift; cmd_export "$@" ;;
  *) sed -n '2,20p' "$0"; exit 1 ;;
esac

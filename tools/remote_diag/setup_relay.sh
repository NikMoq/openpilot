#!/usr/bin/env bash
# Relay (VPS) setup for the comma remote diagnostics channel. Run as root on Ubuntu/Debian.
#
#   sudo bash setup_relay.sh init [--port443]          # user "tunnel", optional sshd on 443, prints host key
#   sudo bash setup_relay.sh add-device "<pubkey>" [remote_port]   # key printed by: diagctl setup
#   sudo bash setup_relay.sh add-home   "<pubkey>" [remote_port]   # key printed by: setup_home.ps1
#   sudo bash setup_relay.sh status
#
# Device key: may only listen on 127.0.0.1:<remote_port> (no shell, no other ports).
# Home key: may only open 127.0.0.1:<remote_port> (ssh -J jump; no shell).
# Env: TUNNEL_USER (default tunnel), NO_RESTART=1 (skip sshd restart, for tests).
set -euo pipefail

TUNNEL_USER="${TUNNEL_USER:-tunnel}"
DROPIN=/etc/ssh/sshd_config.d/comma-diag.conf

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

case "${1:-}" in
  init) shift; cmd_init "$@" ;;
  add-device) shift; cmd_add_device "$@" ;;
  add-home) shift; cmd_add_home "$@" ;;
  status) cmd_status ;;
  *) sed -n '2,12p' "$0"; exit 1 ;;
esac

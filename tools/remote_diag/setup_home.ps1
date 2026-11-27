# Home PC (Windows) setup for the comma remote diagnostics channel.
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\remote_diag\setup_home.ps1 -Relay diag.example.ru
# Creates a dedicated key, adds "comma-relay" and "comma-car" to your SSH config, prints the public key.
# Afterwards: ssh comma-car   (from this PC, also used by Claude Code for remote work)
param(
  [Parameter(Mandatory = $true)][string]$Relay,
  [int]$Port = 443,
  [int]$RemotePort = 22001,
  [string]$TunnelUser = 'tunnel',
  [string]$DeviceUser = 'comma',
  [string]$SshDir = (Join-Path $HOME '.ssh')
)
$ErrorActionPreference = 'Stop'
if ($Relay -notmatch '^[A-Za-z0-9.-]{1,253}$') { throw "Недопустимый адрес сервера: $Relay" }
New-Item -ItemType Directory -Force -Path $SshDir | Out-Null
$key = Join-Path $SshDir 'comma_diag_ed25519'
if (-not (Test-Path $key)) {
  # cmd keeps the empty passphrase argument intact on both Windows PowerShell 5 and PowerShell 7.
  cmd /c "ssh-keygen -q -t ed25519 -C home-comma-diag -N `"`" -f `"$key`""
  if ($LASTEXITCODE -ne 0) { throw 'ssh-keygen завершился с ошибкой (установлен ли OpenSSH Client?)' }
}
$config = Join-Path $SshDir 'config'
$keyPath = $key -replace '\\', '/'
$block = @"
# >>> comma-diag
Host comma-relay
  HostName $Relay
  Port $Port
  User $TunnelUser
  IdentityFile "$keyPath"
  IdentitiesOnly yes
  ServerAliveInterval 15
Host comma-car
  HostName 127.0.0.1
  Port $RemotePort
  User $DeviceUser
  IdentityFile "$keyPath"
  IdentitiesOnly yes
  ProxyJump comma-relay
  ServerAliveInterval 15
  ServerAliveCountMax 4
  StrictHostKeyChecking accept-new
# <<< comma-diag
"@
$existing = if (Test-Path $config) { Get-Content -Raw $config } else { '' }
$cleaned = [regex]::Replace($existing, '(?s)# >>> comma-diag.*?# <<< comma-diag\r?\n?', '')
Set-Content -Path $config -Value ($cleaned.TrimEnd() + "`n`n" + $block + "`n") -Encoding ascii
$public = (Get-Content -Raw "$key.pub").Trim()
Write-Output "SSH-конфигурация обновлена: $config"
Write-Output ''
Write-Output 'На сервере (VPS):'
Write-Output "  sudo bash setup_relay.sh add-home `"$public`" $RemotePort"
Write-Output ''
Write-Output 'На comma (один раз, дома по Wi-Fi), чтобы этот ключ пускал на устройство:'
Write-Output "  ... diagctl setup ... --home-key `"$public`""
Write-Output ''
Write-Output 'Проверка: ssh comma-car "echo ok"'

# Удалённая разработка и диагностика comma

Цель: вы едете, с телефона через удалённый рабочий стол говорите Claude на домашнем ПК «посмотри / поправь».
Claude подключается к comma через ваш VPS, смотрит логи и состояние, правит код, пушит ветку; вы
останавливаетесь, Claude обновляет comma, вы проверяете. Ноутбук в машине не нужен.

```
ПК дома (Claude) ──ssh comma-car──► VPS (ретранслятор) ◄──исходящий SSH── comma в машине (diagd)
                                     127.0.0.1:22001  ◄── -R ──── sshd :22 на comma
```

- comma сама подключается к VPS (работает через раздачу с телефона/CGNAT). Входящих портов на comma нет.
- Защита — SSH: ключ VPS закреплён на comma; ключ comma на VPS может только держать туннель на один порт
  (без оболочки и других портов); ваш домашний ключ на VPS может только перейти к этому порту.
- Режим `always_on`: канал поднят всё время, пока comma работает и есть интернет (телефон в машине).

## Что нужно сделать вам (один раз)

1. **Снять VPS** (Ubuntu 22.04/24.04 или Debian, 1 vCPU / 512 МБ достаточно). Желателен домен.
   Для устойчивости к блокировкам — позже второй VPS в другой стране.
2. **На VPS** (скопировать `tools/remote_diag/setup_relay.sh`):
   ```
   sudo bash setup_relay.sh init --port443
   ```
   Скрипт напечатает `--host`, `--port` и `--host-key` для comma.
3. **На домашнем ПК** (PowerShell, из корня репозитория):
   ```
   powershell -NoProfile -ExecutionPolicy Bypass -File tools\remote_diag\setup_home.ps1 -Relay <IP_или_домен_VPS>
   ```
   Создаст ключ `~/.ssh/comma_diag_ed25519` и записи `comma-relay` / `comma-car` в `~/.ssh/config`,
   напечатает публичный ключ. Этот ключ:
   - на VPS: `sudo bash setup_relay.sh add-home "<ключ>" 22001`;
   - в ваш аккаунт GitHub (Settings → SSH keys) — тогда comma пустит этот ПК по SSH
     (в настройках comma: «Включить SSH» и ваш логин GitHub; при необходимости заново загрузить ключи).
4. **Первичная настройка comma** — дома, comma и ПК в одной Wi-Fi сети (Claude сделает это по SSH):
   ```
   sh /data/openpilot/tools/remote_diag/diagctl.sh setup --host <VPS> --port 443 \
     --host-key "<из шага 2>" --always-on --home-key "<ключ ПК>"
   ```
   Команда напечатает строку `setup_relay.sh add-device "..."` — выполнить её на VPS.
5. Проверка из дома: `ssh comma-car "echo ok"`.

После этого больше ничего настраивать не нужно.

## Как работаем в дороге

| Что | Команда (выполняет Claude с ПК) |
|---|---|
| Состояние сейчас (память, топ процессов, onroad/engaged, Waze/Яндекс, канал) | `ssh comma-car sh /data/openpilot/tools/remote_diag/diagctl.sh live` |
| Логи в реальном времени | `ssh comma-car tail -f /data/log/swaglog.*` и т.п. |
| Пакет диагностики | `diagctl.sh bundle`, затем `scp comma-car:/data/diag/bundles/diag-*.tar.gz .` |
| Обновить comma на ветку после правки | `diagctl.sh update waze --parked --reboot` |
| Откатить на прошлую версию | `diagctl.sh rollback --parked --reboot` |

Защита обновления: запрещено, пока openpilot активен (`IsEngaged`); в режиме onroad (зажигание) нужно
`--parked` — подтверждение, что вы стоите. Перед обновлением запоминается текущий коммит (для отката).
Ветка уже содержит собранные артефакты (`prebuilt`), поэтому обновление — это git checkout и перезагрузка.

## Что реализовано

| Компонент | Файл |
|---|---|
| Настройки (`config.json`, `always_on`, несколько серверов) | `sunnypilot/diag/config.py` |
| Сеанс 1/4/24 ч, журнал `audit.jsonl`, проверка менеджера `SessionGate` | `sunnypilot/diag/session.py` |
| Обратный SSH-туннель, лестница серверов, `proxy_command` | `sunnypilot/diag/transport.py` |
| Служба `diagd` (перечитывает настройки, сама создаёт ключ) | `sunnypilot/diag/diagd.py` |
| `live`, защищённые `update` / `rollback` | `sunnypilot/diag/devops.py` |
| `diagctl` (+ обёртка `tools/remote_diag/diagctl.sh`) | `sunnypilot/diag/diagctl.py` |
| Пакет диагностики с вычисткой секретов | `sunnypilot/diag/bundle.py` |
| Скрипты VPS и ПК | `tools/remote_diag/setup_relay.sh`, `tools/remote_diag/setup_home.ps1` |

Состояние в `/data/diag` (права 0700/0600), не в Params — нативные артефакты не пересобираются.
Только стандартная библиотека Python и OpenSSH, который есть на comma. `diagd` — обычный приоритет.

## Ограничения
- Интернет у comma есть, только пока в машине телефон с раздачей (для работы в дороге этого достаточно).
  Доступ к стоящей машине из дома — только с SIM-картой в comma или домашним Wi-Fi рядом.
- Пункт меню и значок активного канала — при пересборке интерфейса (нужны vendor-библиотеки с устройства).
- Маскирующие транспорты (WSS, VLESS+Reality) — следующий шаг: ARM64-клиенты + `proxy_command`.

## Проверка
- `tools/tests/test_remote_diag.py` — модульные тесты.
- `tools/remote_diag/e2e.sh` — сквозная проверка в одноразовом контейнере с настоящим OpenSSH и git:
  VPS настраивается `setup_relay.sh`, comma — `diagctl setup` (always-on, домашний ключ в `GithubSshKeys`
  как на AGNOS); недоступный первый сервер пропускается; вход «дом → VPS → comma»; ключи не дают оболочку и
  чужие порты; обновление отклоняется при engaged и onroad без `--parked`, обновление и откат через git.

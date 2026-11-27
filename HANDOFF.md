# HANDOFF — ветка `waze` (NikMoq/openpilot)

Обновлено: 27.11.2026. Устройство владельца — клон comma 3 **Mr.One**, интернет через раздачу с телефона (SIM в comma нет),
sunnylink на нём не работает. Контекст проекта и команды — в `CLAUDE.md`.

## Коммиты этой серии (origin/waze)
1. `fd3574f` память mapd: `MemoryGuard` (gc.collect + malloc_trim, M_ARENA_MAX=2, лог `mapd_memory`); причина 92% —
   `config_realtime_process` → `gc.disable()`, циклы никогда не собирались.
2. `79ae285` Waze на мобильном интернете: тайлы по одному (без «всё или ничего»), перенос проверенных ограничений при
   сбое запроса дорог, кэш окон дорог при обрыве, мобильные запросы ≥30 с; разгрузка памяти; `tools/waze_virtual_drive.py`.
3. `75dcb6b` лимит 32 запросов дорог не считается ошибкой.
4. `8533a19` `SunnylinkEnabled` выключает все процессы sunnylink (DaemonProcess с `should_run`).
5. `fb406f3` канал удалённой разработки: `sunnypilot/diag`, `diagctl`, `setup_relay.sh`, `setup_home.ps1`.
6. **Последний коммит (этот)**: маскирующие транспорты + мост загрузок + пересобранный интерфейс (см. ниже).

## Последний коммит — что внутри
- **Транспорты** (`sunnypilot/diag/protocols.py`, `transport.py`, `socks_connect.py`): VLESS+Reality, Hysteria2 (salamander,
  закреплённый сертификат), VLESS XHTTP/gRPC/WS (+ через CDN), Shadowsocks-2022, обычный SSH — лестницей. Помощники —
  официальные Xray-core v26.11.9 и Hysteria v2.13.0 ARM64 в `third_party/diag_transports` (суммы в `VERSIONS.json`).
- **Сервер** `tools/remote_diag/setup_relay.sh`: `init`, `install-xray [--reality-sni --reality-dest --domain]`,
  `install-hysteria`, `export` (одна строка) → `diagctl setup --import <строка>`. Бинарники закреплены по версии и SHA-256.
  Сервер пускает только к своему sshd (127.0.0.1:22) и в интернет на 80/443; частные сети запрещены.
  Xray 26: у `freedom` по умолчанию запрет loopback — в конфиге явно `finalRules allow tcp 127.0.0.1:22`.
- **Мост загрузок** (`sunnypilot/diag/egress.py`, `diagctl route updates|osm direct|bridge|auto`): постоянный SOCKS
  127.0.0.1:1088; обновления — git proxy только для https://github.com/; OSM — env-файл, который читает запуск `mapd`
  (`process_config.py`, `MAPD_LAUNCH`). При остановке diagd всё возвращается на direct.
- **Интерфейс пересобран** (ARM64, `selfdrive/ui/ui`, `main_ru.qm`; хэши в `tools/ui_build/waze_package.json`):
  - панель разработчика: «Удалённый доступ» (ВКЛЮЧИТЬ/ВЫКЛЮЧИТЬ, 1/4/24 ч), «Сервер», «Обновления (GitHub)», «Карты OSM»;
  - боковая панель: индикатор «СЕРВЕР» (В СЕТИ/ПОИСК/ОШИБКА/ВЫКЛ.); канал не настроен — раскладка как раньше;
    sunnylink выкл. — «СЕРВЕР» под температурой вместо sunnylink; sunnylink вкл. — 5 компактных плашек;
  - описание переключателя sunnylink: на неофициальных устройствах держать выключенным;
  - общий заголовок `selfdrive/ui/sunnypilot/qt/diag_channel.h` читает/пишет те же файлы, что diagd/diagctl.
  - скриншоты предпросмотра: `docs/screenshots/remote_diag/` (сборка `--preview-main tools/ui_build/diag_preview.cc`).

## Проверено
- Docker-набор: **1627 passed, 9 skipped**; ruff по изменённым файлам чист.
- `tools/remote_diag/e2e.sh` (OpenSSH, always-on, вход через ретранслятор, ограничения ключей, update/rollback через git) — OK.
- `tools/remote_diag/e2e_transports.sh`: Hysteria2, XHTTP, gRPC, WS, Shadowsocks-2022 — OK (туннель + вход «из дома»).
  Reality отдельно проверен с локальным и настоящим донором (`www.microsoft.com`) — OK; в сквозном сценарии падал из-за
  однопоточного тестового донора — донор исправлен (многопоточный + ALPN), **полный прогон после исправления не повторялся**.
- Мост загрузок через Reality/Hysteria2 в сквозном сценарии не дошёл до проверки (сценарий остановился на Reality);
  модульные тесты моста проходят. **Повторить `e2e_transports.sh`.**
- Сборка интерфейса воспроизводима: чистый `git archive` дал `main_ru.qm` байт в байт и 130/132 объектов как в одобренной
  сборке; отличие бинарника объяснено (одобренную собирали из CRLF-копии + времена файлов в qrc).
- **На устройстве ничего из этого не проверялось.**

## Сборка интерфейса (как делать снова)
Контейнер `pq35-cam-native-arm` (образ `pq35-ui-ru-env:local`): `/opt/sysroot`, `/cam-sdk/vendor`, хост-Qt.
1. `git -c core.autocrlf=false archive HEAD | docker exec -i pq35-cam-native-arm sh -c "mkdir /ui-build-X && tar -x -C /ui-build-X"`
2. правки — только LF (через `git hash-object -w` + `git cat-file blob` или патч, затем убрать `\r`).
3. `python3 tools/ui_build/build.py --device --sysroot /opt/sysroot --vendor-libs /cam-sdk/vendor -j 8` (UI_SOURCE_COMMIT=...).
4. предпросмотр: `build.py --preview-main tools/ui_build/diag_preview.cc`, запуск с `QT_QPA_PLATFORM=offscreen`,
   новые `PARAMS_ROOT=/tmp/diag-preview-*`, `DIAG_ROOT=/tmp/diag-preview-root-*`, cwd `selfdrive/ui`.
5. обновить `tools/ui_build/waze_package.json` (artifacts + source_sha256 по LF) — `test_waze_package.py` проверит.
Текущий снимок сборки: `/ui-build-20261127` в том же контейнере.

## Что сделать владельцу / дальше
- VPS (+домен), затем `docs/REMOTE_DIAG.md` «Что нужно сделать вам»; первичная настройка comma — дома по Wi-Fi.
- Проверить на машине: память (`mapd_memory`), Waze «ready», индикатор «СЕРВЕР», панель разработчика.
- Повторить `e2e_transports.sh` (Reality + мост).
- Идея владельца (оценена как хорошая, не сделана): подтягивать настройки сервера QR-кодом через камеру салона —
  строка `export` (~1.6 КБ) помещается в QR; заодно comma может показать свой публичный ключ QR-кодом на экране.
  Нужен декодер QR (zbar/OpenCV на AGNOS проверить) и доступ к кадрам driver-камеры через VisionIPC; строка содержит
  секреты — принимать только по явному действию в меню.
- Белые списки РФ: только сервер/CDN из списка; ступень лестницы добавляется ещё одним `export` + `setup --add --import`.
- Срок ограничения Waze без сети — 5 мин (политика); менять только по решению владельца.

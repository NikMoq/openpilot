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
6. `f9951d8` маскирующие транспорты + мост загрузок + пересобранный интерфейс (см. ниже).
7. **Последний коммит** (локально, не запушен): настройка канала по QR-коду камерой салона (см. «QR-настройка»).

## QR-настройка (последний коммит)
- **Формат** `sunnypilot/diag/qrformat.py`: та же строка `export` v1, упакованная без потерь в ~300 байт (QR версии 13, ECC M)
  вместо ~1800 символов (версия 34). `decode(encode(x)) == x`; кодировщик отказывает, если не может воспроизвести точно.
  Копия модуля встроена в `setup_relay.sh` (`tools/remote_diag/sync_qrformat.py`; тест проверяет совпадение байт в байт).
- **Сервер**: `setup_relay.sh export --qr [--qr-png F]` — QR в терминале (`qrencode`, ставится сам) + PNG 0600.
- **Декодер** `qrdecode.py` (numpy + stdlib, OpenCV/zbar на AGNOS нет): локальный порог (окно ~20/40 px), искатели 1:1:3:1:1,
  отсев ложных троек по регулярности линий синхронизации, перспектива по размерам искателей, поиск выравнивающих меток,
  остаточная поправка объектива сеткой меток, Рид-Соломон, сегменты. **Модель объектива камеры салона** — «рыбий глаз»
  r=f·θ, f=567 при 1928×1208 (из `common/transformations/camera.py`; там помечено «probably wrong»), сначала с ней, затем без.
  Синтетика: 17 из 18 сценариев (не читаются модули 2,5 px); кадр ~0,4 с на ПК, кадр без кода ~1,1 с; лимит 2 с на кадр.
- **Сканер** `qrscan.py` (процесс `diag_qrscan`) + `qrgate.py` (лёгкий предикат для менеджера): работает, пока UI обновляет
  `qr/request.json` (TTL 60 с) и машина заглушена; камера салона включается тем же предикатом (`driverview`). Найденное → `qr/state.json`
  (без секретов) + токен; применяет только по `qr/confirm.json` с этим токеном: `diagctl.apply_servers(add=True, always_on=True)`.
  После — строка `setup_relay.sh add-device ...` для QR на экране.
- **UI** `selfdrive/ui/sunnypilot/qt/diag_qr.h` (header-only, без Q_OBJECT, контекст переводов `DiagQr`): «Настроить по QR»
  (зеркальный вид камеры салона на всё поле, статус, «Применить», QR add-device) и «Ключ устройства». Бинарник и `main_ru.qm`
  пересобраны (`/ui-build-qr` в `pq35-cam-native-arm`), хэши в `waze_package.json`.
- **Попутно исправлено**: `MAX_SERVERS` 8 → 24 — export с CDN даёт 10 маршрутов, `setup --import` такого сервера падал.
- **Проверено**: Docker-набор 1675 passed, 9 skipped (+ `test_diag_qr.py`); `e2e_transports.sh` с шагом export --qr
  (273 байта, прочитан с кадра «рыбий глаз», маршруты совпали); ruff чист; скриншоты 05–08 в `docs/screenshots/remote_diag/`.
  Мелочь: в тексте экрана «применено» длинный ключ обрезается справа (QR содержит команду целиком).
- **Не проверено на устройстве**: реальная камера Mr.One (модель объектива может отличаться), скорость декодера на Snapdragon 845,
  отображение `CameraWidget` в диалоге.

## Коммит f9951d8 — что внутри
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
- `tools/remote_diag/e2e_transports.sh` (полный прогон 27.11.2026, официальные amd64 Xray v26.11.9 / Hysteria v2.13.0,
  суммы сверены с `setup_relay.sh`): Reality, Hysteria2, XHTTP, gRPC, WS, Shadowsocks-2022 — все OK (туннель + вход «из дома»);
  мост загрузок через Reality и Hysteria2 — github.com HTTP 200, частные сети и чужие порты отклонены, маршруты
  возвращаются на direct при остановке. amd64-бинарники для `/bin_src` качать внутри Docker (python urllib + проверка SHA).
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
- QR-настройка сделана (см. выше), закоммичена локально; на устройстве проверить: «Настроить по QR» с телефона, время распознавания,
  `audit.jsonl` (`qr_scanned`, `qr_applied`). Если камера Mr.One не «рыбий глаз» f=567 — декодер сам пробует и без модели.
- Белые списки РФ: только сервер/CDN из списка; ступень лестницы добавляется ещё одним `export` + `setup --add --import`.
- Срок ограничения Waze без сети — 5 мин (политика); менять только по решению владельца.

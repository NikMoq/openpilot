# CLAUDE.md — контекст проекта для Claude

Русифицированный форк sunnypilot/openpilot для comma 3 (владелец — NikMoq, GitHub `NikMoq/openpilot`).
Пользователь общается по-русски; отвечать по-русски.

## Ветки
- `waze` — текущая рабочая ветка: онлайн-камеры Waze и Яндекс поверх базы камер РФ, автосмена ограничения скорости.
- `stable` — основная установочная ветка (`NikMoq/stable`), `waze` ответвлена от `43f97a9`.
- Другие на remote: `ICBM`, `cam2`, `dev`, `ui9`; локально также `pqplatform`, `res` (VW PQ, ICBM).
- Коммитить/пушить только по явной просьбе пользователя. Устройство (comma) без подтверждения не трогать.

## Где живёт код камер
Всё работает в одном Python-процессе `mapd_manager` (`system/manager/process_config.py`, `always_run`),
1 Гц, `config_realtime_process([0,1,2,3], 5)` — SCHED_FIFO и **`gc.disable()`** (см. `common/realtime.py`).
- `sunnypilot/mapd/mapd_manager.py` — главный цикл: `camera_updater.tick()`, `OsmMapData.tick()`, `MemoryGuard.tick()`.
- `sunnypilot/mapd/live_map_data/osm_map_data.py` — слияние источников, индекс, выбор камеры для управления.
- `sunnypilot/mapd/waze_updater.py`, `waze_policy.py`, `waze/*` — Waze (поток на загрузку, urllib).
- `sunnypilot/mapd/yandex_updater.py`, `yandex_policy.py`, `yandex/*` — Яндекс (поток + дочерний Python-процесс `yandex/native_worker.py`).
- `sunnypilot/mapd/camera_osm_bridge.py`, `camera_provider_roads.py`, `camera_speed_source.py`, `speed_cameras.py`.
- `sunnypilot/mapd/memory_guard.py` — периодический `gc.collect()` + `malloc_trim`, лимит арен malloc, лог `mapd_memory`.
- Предупреждение «Мало оперативной памяти»: `selfdrive/selfdrived/selfdrived.py` (`memoryUsagePercent > 90`), процент из `psutil.virtual_memory().percent` в `system/hardware/hardwared.py`.

## Удалённая диагностика
`sunnypilot/diag/*` (diagd, diagctl, обратный SSH-туннель, пакет диагностики) — см. `docs/REMOTE_DIAG.md`.
Только stdlib + OpenSSH, состояние в `/data/diag`, запуск `diagd` только при активном сеансе (`SessionGate`).
Сквозная проверка с настоящим OpenSSH: `tools/remote_diag/e2e.sh` (одноразовый контейнер).
Транспорты (Xray Reality/XHTTP/WS/gRPC/SS-2022, Hysteria2) и мост загрузок (`egress.py`, `diagctl route`):
`tools/remote_diag/e2e_transports.sh` (нужны x86_64 xray+hysteria в /bin_src и интернет).
ARM64-помощники: `third_party/diag_transports` (версии/суммы в VERSIONS.json). Xray 26: у `freedom` по умолчанию
запрет loopback/частных адресов — на сервере явно `finalRules allow tcp 127.0.0.1:22`.
Сетевые запросы с хоста (curl) запрещены политикой — скачивать внутри Docker (python urllib).
UI канала: панель разработчика (4 строки) и индикатор «СЕРВЕР» в боковой панели; `selfdrive/ui/sunnypilot/qt/diag_channel.h`.

## Тесты (Windows-машина пользователя)
Docker Desktop нужен запущенным (`"/c/Program Files/Docker/Docker/Docker Desktop.exe" &`).
Образ: `docker build -t pq35-cam-python-checks:local -f tools/tests/Dockerfile.camera-deps tools/tests`.
Прогон (Git Bash; не использовать `-w /cam` — Git Bash портит путь, поэтому `cd /cam` внутри):

```
docker run --rm --mount "type=bind,source=C:\Users\МИХАИЛ\Documents\Codex\2026-05-21\nikmoq-openpilot-https-github-com-nikmoq,target=/cam,readonly" --mount "type=bind,source=C:\Users\МИХАИЛ\Documents\Codex\2026-05-21\nikmoq-openpilot-https-github-com-nikmoq\opendbc_repo\opendbc\car\car.capnp,target=/cam/cereal/car.capnp,readonly" pq35-cam-python-checks:local sh -c "cd /cam && PYTHONPATH=/cam/opendbc_repo python -m pytest -c tools/tests/camera_replay_pytest.ini -p no:cacheprovider tools/tests/test_remote_diag.py tools/tests/test_remote_diag_transports.py tools/tests/test_diag_qr.py tools/tests/test_sunnylink_master_switch.py tools/tests/test_mapd_memory_stability.py tools/tests/test_camera*.py tools/tests/test_cityguide*.py tools/tests/test_waze*.py tools/tests/test_yandex*.py tools/tests/test_pq_icbm_release.py tools/tests/test_pq_icbm_wrapper_preflight.py -q --tb=short"
```
Эталон на 29.11.2026: 1689 passed, 9 skipped (~3 мин).
Живая проверка Waze: `tools/waze_virtual_drive.py` (см. HANDOFF.md).

## Интерфейс (Qt, готовый ARM64-бинарник)
`selfdrive/ui/ui` и `main_ru.qm` — артефакты; правка `.cc`/`.ts` без пересборки ничего не меняет на устройстве и
ломает `test_waze_package.py` (хэши в `tools/ui_build/waze_package.json`). Пересборка — в Docker-контейнере
`pq35-cam-native-arm` (образ `pq35-ui-ru-env:local`, кросс-сборка: `/opt/sysroot`, vendor `/cam-sdk/vendor`),
из чистого `git archive` с LF; новые .cc не попадают в сборку (список из compile_commands.json) — общий код только в
header-only файлах. Пошагово — HANDOFF.md «Сборка интерфейса». Скриншоты на ПК: `build.py --preview-main
tools/ui_build/diag_preview.cc` + `QT_QPA_PLATFORM=offscreen`. Пути в Git Bash: внутри `docker exec ... sh -c "..."`.
Устройство владельца — клон comma 3 (Mr.One), интернет через раздачу с телефона, SIM в comma нет. Линт: `ruff check <файлы>`.
В этой среде прямой запуск `python`/`pytest` на хосте блокируется политикой разрешений — тесты гонять через Docker.

## Правила изменений
- Не менять логику допуска/свежести/подтверждения камер и ограничения управления без явного запроса.
- Любая оптимизация должна сохранять поведение; для кэшей — тест эквивалентности с исходной реализацией.
- Новые записи CHANGELOG.md — сверху, по-русски (файл показывается на устройстве).
- Текущее состояние работы и открытые вопросы — в `HANDOFF.md`.

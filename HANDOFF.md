# HANDOFF — ветка `waze`: память и получение камер Waze

Обновлено: 27.11.2026.

## Симптомы (со слов владельца)
1. Comma на Wi‑Fi/мобильном интернете, включены онлайн-камеры. Через время «Мало оперативной памяти,
   92% использовано» → руль отключается, остаётся штатный ACC, включить можно только после перезагрузки
   (selfdrived `lowMemory`: SOFT_DISABLE + NO_ENTRY при >90%).
2. Камеры Waze «очень плохо получаются».
3. При обрывах мобильного интернета камеры Waze должны оставаться из кэша.

## Сделано
### Коммит fd3574f (запушен в origin/waze) — память mapd
- `memory_guard.py`: `mallopt(M_ARENA_MAX,2)`, каждые 30 с `gc.collect()` + `malloc_trim(0)`, каждые 60 с
  `cloudlog.event("mapd_memory", rss_kb, peak_rss_kb, arena_limited, gc_collected)`. Причина: `mapd_manager`
  вызывает `config_realtime_process` → `gc.disable()`, циклы (urllib opener на каждый запрос Waze, сохранённые
  исключения с кадрами и ответами) не собирались никогда.
- `camera_database._HTTPDeadline.connect`: разрыв цикла `last_error`.
- `osm_map_data`: кэш индекса базы РФ; `yandex_policy`: кэш проверки события (`_admission`).

### Следующий набор (в рабочем дереве, не закоммичено на момент записи)
- `waze/tiles.py`: тайлы принимаются по одному; потерянная пачка или повреждённый тайл больше не
  обнуляют все стационарные камеры; `loaded_tile_ids` в результате; ни одного тайла → ошибка как раньше.
- `waze_updater.py`: частичное покрытие → записи загруженных тайлов заменяются, недошедших — сохраняются
  (`fixed:incomplete_coverage`); `_carry_road_evidence` — при `road_lookup_unavailable` сохраняются собственные
  проверенные данные дороги той же камеры (сроки не продлеваются); мобильные запросы не чаще 30 с
  (`MOBILE_MIN_INTERVAL_S`), без штрафа для стационарных; поток загрузки с обычным приоритетом.
- `waze/backend.py`: `ROAD_LOOKUP_UNAVAILABLE` для несостоявшегося запроса дорог; без лишнего `RTClient`.
- `waze/roads.py`: один разбор JSON на окно; при обрыве — кэш окна в пределах 5 мин; `to_dict` неглубокий.
- `camera_provider_roads.py`: кэш разобранной геометрии между тактами (64 записи, ≤2000 точек),
  свежесть и бюджет проекций по-прежнему на каждом такте.
- `camera_osm_bridge.py`: кэш сырых тайлов 32 → 8 МБ.
- `worker_priority.py`: потоки Waze/Яндекса (и дочерние процессы Яндекса) — SCHED_OTHER, nice 10.
- Тесты: `tools/tests/test_waze_acquisition_resilience.py` (+ правка `test_waze_updater.py`).
- Проверка: 1585 passed, 9 skipped (Docker), ruff чисто.

## Виртуальная поездка по Штутгарту (живые серверы Waze, 27.11.2026)
Инструмент: `tools/waze_virtual_drive.py` (Docker, состояние в `--state-dir`, `--mobile` — гостевая сессия RT,
`--outage START:END` — имитация обрыва). Маршрут ~7 км, 50 км/ч виртуально, предупреждение — `find_nearest_camera`, 300 м.
- Только стационарные: 94 камеры (28 скорости, 6 светофорных, 60 муляжей), 26 проверенных ограничений, 7 предупреждений.
- Обрыв на шагах 40–100: камеры и ограничения сохранились, после восстановления те же 7 предупреждений.
- С мобильными (гость зарегистрирован с разрешения владельца): 35 мобильных событий (13 POLICE_WITH_MOBILE_CAMERA,
  3 POLICE_HIDING, 1 NO_SUBTYPE), 12 предупреждений на маршруте, в т.ч. посты/треноги; два ответа сервера 504 —
  восстановились на следующей попытке.
- Не проверено: полный процесс mapd с GPS/шиной сообщений и устройство.

## Что проверить на машине
1. Память: события `mapd_memory` — `rss_kb` выходит на плато; `memoryUsagePercent` < 90 за 1–2 часа.
2. Waze: статус в настройках (`ready`/`partial: N warnings; M verified limits`), число камер должно быть
   стабильным; `SpeedCameraWazeError` может показывать `fixed:incomplete_coverage` при плохой связи — это
   теперь не потеря камер.
3. Обрыв связи (тоннель/без сети): стационарные камеры Waze остаются; ограничение скорости держится до 5 мин.

## Sunnylink: главный выключатель (27.11.2026)
Устройство владельца — клон comma 3 от Mr.One; sunnylink на нём не регистрируется.
- Сделано (Python, работает без пересборки UI): `SunnylinkEnabled` выключает **все** процессы sunnylink.
  Раньше `manage_sunnylinkd` (DaemonProcess) работал всегда и раз в ~65 с перезапускал Python-воркер
  `sunnylinkd`. Теперь `DaemonProcess(..., should_run=sunnylink_enabled_shim)`: при выключении не стартует,
  запущенная группа процессов получает SIGTERM. athenad (без предиката) ведёт себя как раньше.
  Остальные процессы sunnylink уже требовали `SunnylinkEnabled`. Код sunnylink не удалён — совместимость
  с официальными устройствами сохранена. Тест: `tools/tests/test_sunnylink_master_switch.py`.
- Ждёт пересборки UI (нужны vendor-библиотеки Adreno с устройства, `tools/ui_build/build.py --vendor-libs`;
  после — обновить хэши в `tools/ui_build/waze_package.json`). Делать вместе с пунктом меню диагностического канала.
  `selfdrive/ui/sunnypilot/qt/offroad/settings/sunnylink_panel.cc`, описание переключателя `SunnylinkEnabled`:
  - EN: "Master switch for all sunnylink activity. Keep it OFF on unofficial devices (comma 3 clones such as
    Mr.One): sunnylink cannot register there and its background service only wastes memory."
  - RU (`main_ru.ts`): «Главный выключатель всей активности sunnylink. На неофициальных устройствах (клоны comma 3,
    например Mr.One) держите выключенным: sunnylink там не регистрируется, а фоновая служба только тратит память.»
  - Значение по умолчанию `SunnylinkEnabled` = "1" живёт в `params_keys.h` → `params_pyx.so` (тоже артефакт);
    менять только с пересборкой.

## Удалённое управление: фундамент (27.11.2026)
Концепция и настройка — `docs/REMOTE_DIAG.md`. Сделано: `sunnypilot/diag` (config/session/audit, пакет
диагностики с вычисткой секретов, обратный SSH-туннель с закреплённым ключом сервера и лестницей серверов,
`diagd`, `diagctl`), запуск `diagd` менеджером только при активном сеансе. Тесты: `test_remote_diag.py`;
сквозная проверка с настоящим OpenSSH `tools/remote_diag/e2e.sh` прошла (пропуск недоступного сервера,
вход через ретранслятор, ключ туннеля без оболочки и чужих портов).
Доделано под удалённую разработку в дороге: `always_on`, `diagctl setup/live/update/rollback`
(обновление запрещено при IsEngaged, onroad — только с `--parked`), `tools/remote_diag/setup_relay.sh` (VPS),
`setup_home.ps1` (ПК: ключ + `ssh comma-car`), обёртка `diagctl.sh`. Сквозная проверка покрывает всю цепочку,
включая обновление/откат через git. `setup_home.ps1` проверен на этом ПК (во временной папке, не в ~/.ssh).
Осталось от владельца: VPS (+домен), затем шаги из docs/REMOTE_DIAG.md «Что нужно сделать вам».
Дальше по плану: пункт меню (пересборка UI), WSS/Reality через `proxy_command`, второй VPS.

## Решения владельца, которые ещё нужны
- Срок действия ограничения скорости Waze без сети — 5 минут (политика `ROAD_LIMIT_TTL_MS`). Если нужно,
  чтобы управление по камерам Waze работало дольше без интернета, это изменение политики безопасности —
  только по явному решению владельца.

## Не трогали (поведение сохраняли)
- `waze/transport.py`: opener на запрос — циклы теперь собирает MemoryGuard.
- Яндекс `_validate` (dumps+loads до 8 МБ на загрузку) — защитная копия, раз в ≥5 с.
- Идея на потом: защищённый диагностический туннель — не делать без запроса.

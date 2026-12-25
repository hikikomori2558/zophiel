# zophiel-collector

Оркестратор сбора данных — коллекционная рука экосистемы **Zophiel**.
Происхождение: возрождён из пет-проекта `intelligence-platform`
(полный бэкап сервера от 2026-10-01, снят перед деплоем Zophiel;
живой код — `releases/20260803-v5-orchestrator-phase2` и новее).

## Что это

Прослойка между парсерами и Proxy Core: принимает разрешённые задачи,
проверяет цель и политику, раскладывает работу по очередям Redis, запускает
браузерные (camoufox), recon- и OSINT-worker-ы и отдаёт исходные наблюдения
в Zophiel. Нормализация и entity resolution — не здесь.

Прямое назначение в экосистеме: **закрыть дефицит источников Zophiel** —
устойчивый сбор (resilient collection) при недоступности источников:
ретраи, ротация эндпоинтов, браузерный рендер, челленджи паркуются,
а не обходятся скрытно — см. TODO_RU «Неизменные условия».

## Состав

| Кусок | Что внутри |
|---|---|
| `src/scraper_orchestration/` | ядро оркестрации: core (contracts/queues/retries/admission), transport, resilience, storage/artifacts, api, regional, observability; 20 парсеров — от пассивного `regional_source` (conditional GET, детекция челленджей) до активных сканеров за allow-list |
| `scripts/` | `gen_zophiel_profiles.py` (профили больных источников из zophiel.db) и `collect_zophiel.py` (сбор → items Zophiel через родной дедуп) |
| `config/zophiel_feeds/` | профили threat-лент (генерируются из zophiel.db); `config/regional_sources/` — 12 стран официальных реестров (исходные) |
| `tools/` | 22 пинованных upstream-дерева: spiderfoot, bbot, amass, sherlock, maigret, nuclei, reconftw, photon, masscan, nettacker, ivre, gowitness, holehe, ignorant, gitdorker, axiom, trufflehog, zgrab2, zmap и др. (`tools.lock.json`) |
| `docker/` | camoufox-worker (антидетект-браузер для JS-стен), regional-worker, tools/* |
| `deploy/` | helm-чарт scraper-orchestration (scheduler/control-api/worker-pools), egress-guard (nftables), скрипты валидации прода |
| `config/regional_sources/` | 12 стран региональных источников: af, am, az, by, ge, ir, kg, kz, md, tj, ua, uz |
| `docs/` | 12 RU-документов: архитектура, границы, контракты наблюдений, security control plane, спека автономного control-plane + `history/` (экспорт чат-контекста разработки) |
| `tests/` + `.github/workflows/ci.yml` | тесты и CI |

Оригинальный README платформы и исполняемый backlog: [`README_ORIGINAL.md`](README_ORIGINAL.md),
[`TODO_RU.md`](TODO_RU.md).

## Интеграция с Zophiel

Контракт моста: [`docs/ZOPHIEL_BRIDGE.md`](docs/ZOPHIEL_BRIDGE.md) —
worker-наблюдения → очередь доставки → items-таблица Zophiel (dedup,
prefilter, embedding как обычно). Коллектор не знает про ML, Zophiel
не знает про парсеры; между ними только контракт.

## Политика активных тулзов (решение владельца, 2026-10-07)

Владелец одобрил активные парсеры: качественную инфу иначе не добыть. Все 22
дерева `tools/` и 20 парсеров восстановлены. Пассивный `regional_source`
остаётся дефолтным путём (без разрешений); активные — за admission-механизмом
платформы, который и был спроектирован для этого:

- `Settings.active_scan_allowed_domains` / `allowed_cidrs` — allow-list целей;
- action forbidden by default: неизвестный парсер = активный = запрещён;
- approval с digest/TTL/бюджетом; kill switch на каждый run;
- прокси только из одобренных оператором endpoint-ов.

То есть «активно» ≠ «без ограничений»: каждый активный запуск виден,
авторизован, ограничен по цели и времени.

## Чего здесь сознательно нет

- **Секретов** — старые server-identity остаются в бэкапе
  (`server_backup/extracted/root/*-secrets/`), новые кладём в `.secrets/`.
- **`releases/`** (314 МБ замороженных дублей) — живое дерево новее.
- **Томов БД** — данные лежат в `server_backup/extracted/pre_zophiel_backup/dbdata/`
  (postgres-том stage0a 75 МБ, redis 34 МБ). `pg_dumpall.sql` пустой —
  SQL-дамп не снялся, поднимать только docker-томами той же мажорной версии PG.

## Безопасность

Действие запрещено по умолчанию. Approval ограничен capability/целью/
бюджетом/TTL, digest меняется при смене argv/template. Cookie/token/OTP
не пишутся в Redis, task, audit, trace, metrics. 403/CAPTCHA/MFA паркуют
задачу в `scraper:access-challenges`. Kill switch с deadline и бюджетом
на каждый run. Полный список: TODO_RU «Неизменные условия» (10 пунктов).

## Автоматизация активного парсинга (2026-10-07)

Три контура, все в бою:

**Капча** (`src/scraper_orchestration/captcha/`): маршрутизатор по типу —
image → локальный ddddocr ($0); turnstile/recaptcha-v3 → камуфляж-браузер,
затем **Boterdrop-Solver** (tools/boterdrop, сервис :64503, MIT): Turnstile,
cf_clearance, AWS-WAF, reCAPTCHA v3 — локально, без платных API;
рекурс — 2captcha-совместимый адаптер (выключен без `CAPTCHA_API_KEY`).
rate_limit капчей не лечится — паузой и ротацией личности.
Живой прогон: turnstile через роутер — токен за 3.7с.

**Пул camoufox** (`docker/camoufox-pool.compose.yml` + `scripts/camoufox_pool.py`):
2 контейнера (host-net, порты 64501/64502), fetch-сервис на FastAPI внутри.
Менеджер (крон */5): health → рестарт, память >850МБ → рестарт (утечки
Firefox), плановая мутация отпечатка раз в 4ч/300 запросов. Телеметрия в
`data/camoufox_pool_telemetry.jsonl` — датасет под минимодель предсказания
замены контейнера (следующая итерация).

**Мутации парсинга** (`src/scraper_orchestration/mutation/`): лестница
direct → proxy(xray) → camoufox → camoufox+капча. Челлендж → эскалация,
20 успехов подряд → деэскалация. Состояние per-source в
`config/parsing_state.json`. Мутации: ротация UA, случайный отпечаток,
джиттер задержек.

E2E-доказательство: reddit r/netsec (403-стена) — лестница дошла до
camoufox, 25 items, 16 новых в prod-БД. Сьют: 311 passed.

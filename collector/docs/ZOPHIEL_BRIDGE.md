# Мост zophiel-collector → Zophiel

Статус: черновик контракта v1 (2026-10-07).
Стороны: `RawObservationEnvelope` (schema_version 1, `core/contracts.py`)
→ таблица `items` Zophiel (`zophiel/db.py`).

Принцип: коллектор не знает про ML, Zophiel не знает про парсеры.
Между ними — один адаптер доставки и один контракт.

## Поток

```text
worker → scraped:validated (Redis)
      → bridge-adapter (этот проект, src/.../delivery/zophiel.py)
      → Zophiel: POST /api/items/bulk  (или прямой INSERT в sqlite/WAL)
      → Zophiel дальше сам: dedup(guid/title_hash) → prefilter →
        embedding → novelty → kill-chain → TG-алерты
```

## Маппинг полей (Envelope → items)

| Envelope | items | Правило |
|---|---|---|
| `observation_id` (sha256) | `guid` | `obs:<hash>` — уникальность сохраняется, дедуп уровня 1 работает |
| `source_url` | `url_norm` | как есть; `guid` остаётся observation-id, не URL |
| `provenance.tool` + `parser_type` | `first_source_id` | через таблицу `sources`: bridge поддерживает маппу `parser_type → source_id`, регистрирует источник `collector/<parser_type>` при первом появлении |
| `raw_data.title` / первое поле-заголовок | `title` | нет заголовка → `parser_type + observed_at` |
| `raw_data` (сериализованный JSON, поля: text/summary/description) | `body` | конкатенация текстовых полей до 8 КБ; полная структура — в артефакт |
| `observed_at` | `published_at`, `fetched_at` | published_at у нас = момент наблюдения (у источника своей даты в raw-наблюдении часто нет) |
| артефакт из `artifacts[]` | `raw_path` | локальный путь после стягивания; Zophiel хранит только путь |

Не переносятся: `tenant/project/campaign` (single-tenant Zophiel),
`authorization_scope` (внутренний guard), `sensitivity/retention_until`
(Zophiel — personal tool, retention дефолтный).

## Обратный поток: что Zophiel просит собрать

Zophiel знает дефициты (меньше всех собираемые/битые источники,
`sources.health`). Bridge читает `sources` Zophiel:
- источники со статусом ошибок/403 → кандидат на браузерный обход
  (camoufox-worker, парковка в `access-challenges`, не stealth-обход);
- целевые темы (классы-карлики: supply_chain, identity_auth) →
  задачи на OSINT-инструменты (spiderfoot/bbot профили) по ключевым словам.

Запрос задачи: `POST /tasks` этого оркестратора с `target_url`,
`parser_type: camoufox_fetch|osint_lookup|regional_source` и policy-полями.

## Правила безопасности при переносе

1. В Zophiel уходят только `internal`-наблюдения; `restricted` остаются
   в artifacts-хранилище коллектора, в items — только метаданные.
2. Секреты (cookie/token/OTP) не существуют в Envelope по контракту —
   bridge дополнительно фильтрует `raw_data` по deny-list ключей
   (token, session, cookie, api_key, password).
3. Bulk-загрузка идемпотентна: повторная доставка того же observation_id
   не создаёт дубль (ON CONFLICT(guid) DO NOTHING).

## Что сделать, чтобы заработало (порядок)

1. Поднять Redis (docker-compose.yml этого проекта уже готов).
2. Написать `src/scraper_orchestration/delivery/zophiel.py`
   (адаптер: чтение `scraped:validated` → маппинг выше → bulk insert).
3. Один браузерный парсер на camoufox для заблокированных RSS/страниц.
4. Регистрация источников `collector/*` в sources Zophiel.
5. Сделать читаемый Zophiel-статус: `/api/collector/stats` (очереди,
   DLQ, access-challenges) — в TG-бот командой `/collect`.

# Полный каталог входов и выходов

Статус документа: wire-контракты текущей реализации. Я собрал здесь HTTP API, Redis keys/streams,
task payloads, результаты, артефакты и внешние сетевые зависимости. Это каталог транспорта, а не
онтология данных.

## Главная граница

Я принимаю `ScrapeTask`, выполняю только разрешённый сбор и выдаю две атомарно связанные формы:

```text
payload      = legacy ScrapedRecord JSON
observation  = RawObservationEnvelope JSON
```

`payload` нужен существующим потребителям. `observation` — официальный вход в downstream projector.
Поле намеренно не называется `data`, потому что entity layer ожидает там уже проверенный
`RawDocument`. Если просто переименовать эту хрень, потеряются mapping, tenant policy и security
context.

## 1. HTTP-входы Control API

Base address в Compose: `http://127.0.0.1:8090`. OpenAPI/Swagger/ReDoc отключены.

### Аутентификация

Все control endpoint-ы, кроме `healthz`, `readyz` и `metrics`, требуют:

```http
Authorization: Bearer <token>
```

`API_TOKEN` даёт legacy admin-доступ. `API_TOKENS` задаёт scoped tokens:

```text
token-value:scope-a,scope-b;another-token:scope-c
```

Разрешённые scopes:

```text
admin
tasks:write
streams:read
workers:read
dlq:read
dlq:requeue
challenges:read
challenges:request-approval
challenges:resume
approvals:read
approvals:approve
approvals:deny
approvals:revoke
sources:read
```

Если оба параметра пусты, защищённые маршруты возвращают `503 api_auth_not_configured`; анонимного
режима нет.

### Маршруты

| Метод и путь | Scope | Вход | Успешный выход |
| --- | --- | --- | --- |
| `GET /healthz` | нет | нет | `{"ok":true}`; `503`, если Redis недоступен |
| `GET /readyz` | нет | нет | `ok` и bounded readiness Proxy Core |
| `GET /metrics` | нет | нет | Prometheus text format |
| `POST /tasks` | `tasks:write` | `ScrapeTask` JSON | `202 EnqueueResponse` |
| `GET /streams` | `streams:read` | нет | длины рабочих/control streams |
| `GET /workers` | `workers:read` | нет | массив `WorkerHeartbeat` |
| `GET /dlq?count=N` | `dlq:read` | `count` от 1 до 500 | массив DLQ entries |
| `POST /dlq/{id}/requeue?reset_attempt=true` | `dlq:requeue` | stream message ID | старый и новый message ID |
| `GET /regional-sources` | `sources:read` | `country_code`, `active_only` | массив source summaries |
| `GET /access-challenges?count=N` | `challenges:read` | `count` от 1 до 500 | непросроченные challenges |
| `POST /access-challenges/{id}/approval-requests` | `challenges:request-approval` | purpose и requested lease TTL | `201 OperatorApprovalRequest` |
| `GET /approval-requests/{request_id}` | `approvals:read` | request ID | `OperatorApprovalRequest` |
| `POST /approval-requests/{request_id}/approve` | `approvals:approve` | literal `approved=true` | подписанный `ApprovalLease` |
| `POST /approval-requests/{request_id}/deny` | `approvals:deny` | причина отказа | `200 OperatorApprovalRequest` со state `denied` |
| `GET /approval-leases/{approval_id}` | `approvals:read` | approval ID | проверенный `ApprovalLease` |
| `POST /approval-leases/{approval_id}/revoke` | `approvals:revoke` | причина отзыва | `204 No Content` |
| `POST /access-challenges/{id}/resume` | `challenges:resume` | `approval_id` | старый и новый message ID |

`AccessChallengeResumeRequest` имеет единственное поле:

```json
{"approval_id": "one-use-approval-id"}
```

Старый boolean-only resume отклоняется как `422`. API не принимает cookie, CAPTCHA token, MFA-код,
пароль или произвольный session material; `SecretRef` пока не реализован.

### Входы approval endpoint-ов

Operator-controlled configuration:

| Переменная | Ограничение | Назначение |
| --- | --- | --- |
| `APPROVAL_SIGNING_KEY` | непустой секрет минимум 32 UTF-8 байта | общий HMAC key control API и worker-ов; без него контур fail closed |
| `APPROVAL_REQUEST_TTL_SECONDS` | 60–3600, default 900 | максимум жизни pending request |
| `APPROVAL_LEASE_MAX_TTL_SECONDS` | 60–3600, default 900 | верхняя граница requested one-use lease TTL |

Создание request:

```json
{
  "purpose": "Возобновить одну проверенную оператором задачу",
  "lease_ttl_seconds": 300
}
```

- `purpose`: 8–1000 символов;
- `lease_ttl_seconds`: 60–3600, default 300, дополнительно не выше
  `APPROVAL_LEASE_MAX_TTL_SECONDS`.

Решение approver-а:

```json
{"approved": true}
```

Token principal, записанный в request как `requested_by`, не может сам одобрить этот request:
`approve` вернёт `403 approval_self_approval_forbidden`, даже если token имеет
`approvals:approve`. Сравниваются token-principal fingerprints, а не подтверждённые
учётные записи людей. Поэтому контур ещё не реализует human identity и полноценное
обязательное two-person согласование.

Явное отклонение pending request:

```json
{"reason": "Оператор не подтвердил право на повторный запуск"}
```

`reason` имеет длину 8–1000 символов. Deny атомарно переводит pending request в `denied`,
не создаёт lease и возвращает обновлённый `OperatorApprovalRequest`.

Все approval/resume body-модели работают с `extra="forbid"`: cookie, OTP, token или любое другое
незаявленное JSON-поле даёт `422`, а не молча игнорируется. Это ещё не DLP: строковые `purpose` и
`reason` не умеют надёжно распознавать вставленный человеком секрет, поэтому секреты туда не передаю.

Отзыв lease:

```json
{"reason": "Оператор отменил разрешение до запуска"}
```

`reason` отзыва также имеет длину 8–1000 символов.

### `OperatorApprovalRequest`

| Поле | Смысл |
| --- | --- |
| `schema_version` | literal `1` |
| `request_id` | UUID запроса |
| `challenge_message_id` | точная Redis message припаркованного challenge |
| `task_id`, `tenant_id` | привязка задачи и tenant context |
| `capability` | сейчас только `challenge.resume` |
| `target_scope` | `v1-<sha256>` guard scope либо null |
| `task_digest` | SHA-256 смысла задачи |
| `purpose` | объяснение запрашиваемого действия |
| `requested_by` | fingerprint token principal requester-а |
| `requested_lease_ttl_seconds` | запрошенный TTL lease |
| `requested_at`, `expires_at` | timezone-aware timestamps |
| `state` | enum `pending`, `approved`, `denied`, `expired`; HTTP flow атомарно переводит pending в approved или denied |
| `approved_by`, `approved_at`, `approval_id` | заполнены только для approved request |
| `denied_by`, `denied_at`, `denial_reason` | заполнены только для denied request |

Request expiry равен минимуму из срока challenge и `APPROVAL_REQUEST_TTL_SECONDS`; Redis key
исчезает по TTL.

### `ApprovalLease`

| Поле | Смысл |
| --- | --- |
| `schema_version` | literal `1` |
| `approval_id`, `request_id` | идентификаторы разрешения и request |
| `challenge_message_id`, `task_id`, `tenant_id` | неизменяемая привязка |
| `capability` | `challenge.resume` |
| `target_scope`, `task_digest`, `purpose` | границы действия |
| `approved_by`, `policy_version` | approver fingerprint и default `approval-v1` |
| `issued_at`, `expires_at` | срок действия |
| `max_uses` | literal `1` |
| `state` | `active`, `bound`, `consumed`, `revoked` |
| `bound_stream_message_id`, `consumed_at` | online lifecycle |
| `revoked_at`, `revoked_by`, `revoke_reason` | данные отзыва |
| `signature_algorithm`, `signature` | `hmac-sha256` и 64 lowercase hex |

Lease TTL равен минимуму из оставшегося срока challenge, requested TTL и
`APPROVAL_LEASE_MAX_TTL_SECONDS`. Immutable grant fields подписываются HMAC; online state fields
меняются только атомарными Redis transitions и намеренно исключены из signing payload.

### `EnqueueResponse`

```json
{
  "task_id": "uuid-or-caller-id",
  "stream_message_id": "1720000000000-0",
  "duplicate": false,
  "proxy_session_id": null
}
```

При дедупликации `stream_message_id=null`, `duplicate=true`, HTTP status остаётся `202`.

### Основные ошибки `POST /tasks`

| HTTP | Причина |
| --- | --- |
| `401` | token отсутствует или неверен |
| `403` | scope token недостаточен, active target не разрешён или requester principal пытается self-approve |
| `422` | схема, parser type, regional profile, proxy или sticky mode не прошли policy |
| `429` | global/per-scope admission limit |
| `503` | API authentication не настроена или инфраструктура недоступна |

Approval endpoints дополнительно используют:

| HTTP | Причина |
| --- | --- |
| `404` | challenge, request или lease отсутствует |
| `409` | request уже решён, подпись/привязка нарушена, lease не active либо transition/integrity check отклонён; сюда относится revoke consumed lease |
| `410` | request, lease или challenge истёк/исчез |
| `422` | TTL выше policy, неверная схема или legacy boolean resume |
| `503` | `APPROVAL_SIGNING_KEY` не настроен |

## 2. Общий вход `ScrapeTask`

Pydantic запрещает неизвестные top-level поля и non-finite JSON numbers.

| Поле | Тип | Обязательность/смысл |
| --- | --- | --- |
| `schema_version` | literal `1` | необязательно, default `1` |
| `task_id` | string | генерируется UUID, если отсутствует |
| `target_url` | HTTP(S) URL | обязательно для любого parser, userinfo запрещён |
| `parser_type` | non-empty string | обязательно, должен быть в registry |
| `tenant_id` | non-empty string | default `default`; пока caller-supplied |
| `project_id` | string/null | необязательно |
| `campaign_id` | string/null | необязательно |
| `domain` | string/null | заполняется host из `target_url`, если отсутствует |
| `correlation_id` | string/null | trace/correlation, необязательно |
| `priority` | integer | default `100` |
| `attempt` | integer | default `1`; API перезаписывает max attempts из Settings |
| `max_attempts` | integer | API устанавливает `TASK_MAX_ATTEMPTS` |
| `deadline_at` | RFC 3339 datetime/null | timezone обязателен |
| `dedupe_key` | string/null | идемпотентность submission внутри TTL |
| `proxy_mode` | `stateless`/`sticky` | default `stateless` |
| `proxy_session_id` | string/null | только для реально включённой sticky integration |
| `headers` | object string→string | parser-specific ограничения |
| `payload` | JSON object | parser-specific allow-listed параметры |
| `approval` | `ApprovalBinding`/null | internal binding, добавляется атомарно при resume; клиенту не надо подставлять его вручную |
| `created_at` | RFC 3339 datetime | генерируется при отсутствии |

`ApprovalBinding` не является секретом и содержит только `approval_id`, capability, task digest и
expiry. Одного поддельного binding недостаточно: worker требует существующий подписанный lease,
проверяет все bindings и атомарно погашает его для точного stream message ID.

Важно: верхний `ScrapeTask` запрещает неизвестные top-level поля, но `payload` остаётся общим
JSON-объектом. Adapter валидирует только используемые им поля; это пока не техническая гарантия DLP.
Cookie, OTP, bearer token, пароль и CAPTCHA-answer в `payload`, `headers`, URL или свободный текст не
передаю: task сериализуется в Redis. До появления `SecretRef` secret-dependent flow считается
неподдерживаемым.

`approval_task_digest` хеширует весь task, кроме изменяемого `attempt` и добавляемого после решения
поля `approval`. Поэтому target, payload, tenant/project/campaign, deadline и proxy/session context
остаются связаны с разрешением.

Текущие API tokens не связаны с tenant. Поэтому `tenant_id`, `authorization_scope` и envelope сами
по себе не являются доказательством полномочий; downstream projector обязан получить доверенное
policy decision отдельно.

## 3. Parser-specific входы

У всех active parser-ов фактическая цель повторно проверяется worker-ом. Задача, записанная напрямую
в Redis, не обходит target allow-list.

`proxy_url`, если adapter его допускает, должен в точности совпасть с `TOOL_HTTP_PROXY_URL`,
`TOOL_SOCKS_PROXY_URL` или записью `TOOL_ADDITIONAL_ALLOWED_PROXY_URLS`. URL proxy не попадает в
`acquisition_parameters`.

### Browser и региональные источники

| `parser_type` | Целевой вход | Обязательный payload | Допустимый payload/headers |
| --- | --- | --- | --- |
| `company_profile` | `target_url` | нет | `headers` передаются странице; имена фиксируются в acquisition metadata |
| `regional_source` | точный profile endpoint | `source_id` | `query`, approved `proxy_url`; headers только `Accept-Language`, `If-Modified-Since`, `If-None-Match` |

У `regional_source.payload.query` разрешены только параметры конкретного профиля. Типы:
`string`, `integer`, ISO date или enum; неизвестный ключ отклоняется.

Активные профили на момент этого документа:

| `source_id` | Endpoint | Параметры query |
| --- | --- | --- |
| `kg_open_data_catalog` | `https://data.gov.kg/api/3/action/package_show` | обязательный `dataset_id` |
| `kz_legal_entities_open_data` | `https://data.egov.kz/api/v4/gbd_ul/v1` | обязательный 12-значный `bin`; API key из env |
| `ua_nazk_declarations` | `https://public-api.nazk.gov.ua/v2/documents/list` | проверяемые фильтры деклараций |
| `ua_data_gov_dataset_metadata` | `https://data.gov.ua/api/3/action/package_show` | обязательный `dataset_id` |
| `ua_prozorro_tender_feed` | `https://public-api.prozorro.gov.ua/api/2.5/tenders` | bounded `offset`, `limit`, `mode`, `opt_fields` |

Остальные записи каталога имеют `source_only`, `manual` или `quarantined` и не исполняются worker-ом.

### Username/OSINT

| `parser_type` | Обязательно | Дополнительно и границы |
| --- | --- | --- |
| `sherlock_lookup` | `username` | `request_timeout_seconds` 1–120, `sites` до 50 |
| `maigret_lookup` | `username` | `top_sites` 1–5000, `sites` до 50 |
| `holehe_email_lookup` | syntactically valid `email` | `request_timeout_seconds` 1–60 |
| `ignorant_phone_lookup` | digits-only `country_code`, `phone` | `request_timeout_seconds` 1–60 |
| `toutatis_instagram_lookup` | `username` либо digits-only `instagram_id` | `request_timeout_seconds` 5–60, `advanced_lookup` boolean |

Toutatis дополнительно читает `TOUTATIS_SESSION_FILE`. Session value не передаётся task-ом.
Holehe/Ignorant/Toutatis считаются privacy-sensitive active parsers и находятся под default-deny
target authorization.

### HTTP/частично HTTP recon

| `parser_type` | Обязательно | Дополнительно и границы |
| --- | --- | --- |
| `spiderfoot_scan` | `target` IP/domain | `max_threads` 1–20; `modules` до 50 либо `use_case`=`passive\|footprint\|investigate`; `event_types` до 100 |
| `nuclei_scan` | общий `target_url` | `tags` до 50; `severities` из `info,low,medium,high,critical,unknown`; `template_ids` до 100 |
| `bbot_scan` | `target` | `preset`=`subdomain-enum\|email-enum\|spider\|web`; `passive_only` default true; `modules` до 50 |
| `amass_enum` | `domain` | `idle_timeout_minutes` 1–60; `active` boolean |
| `nettacker_scan` | `target` | timeout 1–60; `threads` 1–20; `parallel_modules` 1–10; allow-listed `modules` |
| `favfreak_favicon_scan` | общий `target_url` | `request_timeout_seconds` 1–60 |
| `photon_crawl` | общий `target_url` | `crawl_level` 1–3; `threads` 1–10; `delay_seconds` 0–10; timeout 1–60 |
| `gowitness_capture` | общий `target_url` | `page_timeout_seconds` 5–180; `delay_seconds` 0–20 |
| `trufflehog_repository_scan` | credential-free HTTP(S) repo URL | `concurrency` 1–8; `max_depth` 1–10000 |

Nuclei всегда запускается только с HTTP templates из операторского каталога, без task-supplied
flags. Nettacker modules ограничены:

```text
http_html_title_scan
server_version_vuln
ssl_expired_certificate_vuln
ssl_expiring_certificate_scan
ssl_self_signed_certificate_vuln
status_scan
subdomain_scan
web_technologies_scan
```

Если modules не заданы, Nettacker использует `status_scan`.

### Direct/raw/local

| `parser_type` | Обязательно | Дополнительно и границы |
| --- | --- | --- |
| `masscan_scan` | IPv4 `cidr`, непустой `ports` | `rate` 1–100000 и не выше `TOOL_MAX_RATE` |
| `zmap_scan` | IPv4 `cidr` | `port` 1–65535; `rate` с operator cap; `cooldown_seconds` 1–60 |
| `zgrab2_grab` | `source_scan_task_id`, `service.host`, `service.port` | `service.protocol`, default `banner`; `use_https` только для HTTP |
| `ivre_query` | нет | `query`=`scancli\|view`; `host`; `service`; `port`; `limit` 1–10000 |

`ports` Masscan — массив до 128 одиночных портов или диапазонов, например `["80", "443",
"8000-8100"]`.

Протоколы ZGrab2:

```text
amqp091 bacnet banner dnp3 ftp http imap ipp jarm memcached modbus mongodb
mqtt mssql mysql ntp oracle pop3 postgres rdp redis smb smtp ssh telnet tls
```

ZGrab2 обязан получать конкретный обнаруженный service object, а не произвольный широкий target.
IVRE выполняет только локальный read-only query и не запускает импорт/scan.

## 4. Файловые и конфигурационные входы

| Вход | Путь/переменная | Назначение |
| --- | --- | --- |
| Settings | environment/`.env` | Redis, proxy, worker, admission, storage, API |
| Regional catalog | `config/regional_sources/*.json` | проверенные source policies |
| Country passports | `docs/country_targets/*.md` | исследовательская документация, не runtime input |
| Nuclei templates | `config/tools/nuclei-templates/` | операторский pinned template set |
| Toutatis session | `TOUTATIS_SESSION_FILE` | read-only secret file |
| Masscan exclusions | `MASSCAN_EXCLUDE_FILE` | operator-owned exclude list |
| ZMap blocklist | `ZMAP_BLOCKLIST_FILE` | operator-owned blocklist |
| ZGrab2 blocklist | `ZGRAB2_BLOCKLIST_FILE` | operator-owned blocklist |
| IVRE config/DB | `/etc/ivre.conf`, mounted state | BYO pre-populated read model |
| Upstream source | `tools/<tool>` | read-only provenance/build input |

`tools/` не является местом для adapter fixes. Изменения интеграции находятся в `src/` и
`docker/`.

## 5. Внешние сетевые входы и зависимости

| Система | Направление | Контракт |
| --- | --- | --- |
| Redis | двусторонний | Streams/ZSET/SET/TTL keys |
| Agentic Proxy Core data plane | worker → `PROXY_CORE_URL` | HTTP forward proxy/CONNECT |
| Agentic Proxy Core management | API/worker → `PROXY_CORE_MANAGEMENT_URL` | `/ready`, `/stats`; read-only |
| Regional endpoints | regional worker → exact HTTPS URL | один profile GET, strict TLS, bounded body |
| S3-compatible store | worker → S3 API | `PutObject`, optional SSE/KMS |
| OTLP collector | process → gRPC endpoint | spans, если включено |
| Tool targets/providers | tool worker → сеть | согласно network contract adapter-а |

Текущий Proxy Core не предоставляет совместимый SOCKS listener или sticky-session lifecycle.
`TOOL_SOCKS_PROXY_URL` указывает на отдельный операторский сервис.

## 6. Redis-входы и маршрутизация

Публичный task prefix: `scraper:tasks`. Реальные worker queues:

```text
scraper:tasks:<parser_type>
```

Stream entry имеет одно строковое поле:

```text
payload = <ScrapeTask JSON>
```

При включённом scheduler `POST /tasks` сначала кладёт сериализованный task во frontier ZSET.
Scheduler переносит due items в parser-specific stream. Запись напрямую в stream считается
внутренним интерфейсом: producer обязан соблюдать тот же контракт, а worker всё равно повторит
target/proxy проверки.

## 7. Успешный выход `ScrapedRecord`

| Поле | Смысл |
| --- | --- |
| `schema_version` | literal `1` |
| `task_id`, `parser_type` | связь с execution |
| `tenant_id`, `project_id`, `campaign_id` | caller context |
| `authorization_scope` | non-reversible guard token, не юридическое approval |
| `correlation_id` | trace context |
| `source_url`, `scraped_at` | источник и время |
| `data` | structurally decoded source-native object |
| `source_media_type`, `source_schema` | формат источника |
| `normalization_state` | всегда `raw` |
| `tool_revision`, `tool_image_digest` | provenance версии |
| `sensitivity` | `internal` или `restricted` |
| `retention_until` | верхняя граница retention либо null |
| `artifacts` | immutable refs |
| `acquisition_parameters` | secret-free query scope |
| `metadata` | transport/execution provenance |
| `content_hash` | hash legacy `data` |

## 8. Официальный выход `RawObservationEnvelope`

Envelope переносит те же исходные данные как `raw_data`, но имеет отдельные
`observation_id=sha256:<content_hash>`, deterministic identity и поле `provenance` вместо legacy
`metadata`.

Hash включает:

- parser type и source URL;
- `raw_data`;
- acquisition parameters;
- media type/schema;
- tool revision;
- identities артефактов.

Он не включает volatile task time, tenant, campaign или authorization guard. Поэтому consumer
обязан partition-ить доступ по tenant/policy отдельно.

Unknown top-level fields запрещены. Consumer должен reject/quarantine неизвестную schema version,
а не угадывать.

## 9. Формы результата по parser type

| Parser | Основная форма `data/raw_data` | Специальные success artifacts |
| --- | --- | --- |
| `company_profile` | requested/final URL, status, redacted headers | полный HTML, `restricted` |
| `regional_source` | source metadata, response metadata, structurally decoded document | raw response body при включённом artifact store; для document/binary transports он обязателен |
| `sherlock_lookup` | input username + CSV rows | исходный CSV |
| `maigret_lookup` | input username + NDJSON records | исходный NDJSON |
| `spiderfoot_scan` | `events` | нет отдельного success file |
| `nuclei_scan` | `records` JSONL | нет отдельного success file |
| `bbot_scan` | `events` JSONL | нет отдельного success file |
| `amass_enum` | input domain + native records | нет отдельного success file |
| `nettacker_scan` | `report` array | исходный JSON, если непустой |
| `masscan_scan` | CIDR, ports, observations | нет отдельного success file |
| `zmap_scan` | CIDR, port, observations | нет отдельного success file |
| `zgrab2_grab` | source task ID, service object, records | нет отдельного success file |
| `ivre_query` | query mode + records | нет отдельного success file |
| `holehe_email_lookup` | source-native wrapper JSON | нет отдельного success file |
| `ignorant_phone_lookup` | source-native wrapper JSON | нет отдельного success file |
| `toutatis_instagram_lookup` | source-native wrapper JSON | нет отдельного success file |
| `favfreak_favicon_scan` | fetch/hash observation | favicon bytes |
| `photon_crawl` | exported JSON document | exported JSON и bounded dataset files |
| `gowitness_capture` | JSONL records | JSONL и screenshots |
| `trufflehog_repository_scan` | repository URL, verification=false, redacted findings | raw secret-bearing stdout не сохраняется |

Отсутствие отдельного artifact не означает отсутствие результата: source-native records находятся
в envelope. Success stdout сохраняется отдельным artifact только там, где adapter это явно
реализует.

## 10. `ArtifactRef`

```json
{
  "kind": "browser_source_html",
  "uri": "s3://bucket/prefix/tenant/parser/date/task/success/00-browser_source_html.html",
  "content_type": "text/html; charset=utf-8",
  "size_bytes": 4096,
  "original_size_bytes": 4096,
  "sha256": "64-lowercase-hex",
  "truncated": false,
  "sensitivity": "restricted",
  "created_at": "2026-07-15T10:00:00Z"
}
```

Local URI использует `file://`; S3 URI — `s3://`. Consumer обязан получить bytes и проверить
SHA-256. URI сам по себе не является доказательством целостности.

Success artifacts больше `ARTIFACT_MAX_BYTES_PER_FILE` приводят к failure. Failure artifacts могут
быть обрезаны и обязаны указать исходный размер.

## 11. Остальные Redis-выходы

| Key/stream | Тип | Поле/значение | Назначение |
| --- | --- | --- | --- |
| `scraped:validated` | Stream | `payload`, `observation` | успешный результат |
| `scraper:failed` | Stream | `payload=TaskFailure` | неудачная попытка, для которой запланирован retry |
| `scraper:dlq` | Stream | `payload=TaskFailure` | исчерпанный/non-retryable failure |
| `scraper:malformed` | Stream | `payload` quarantine object | невалидное входное сообщение |
| `scraper:expired` | Stream | task, reason, expired_at | deadline истёк во frontier |
| `scraper:access-challenges` | Stream | `payload=AccessChallenge` | parked CAPTCHA/WAF/rate-limit |
| `scraper:audit` | Stream | `payload=AuditEvent` | control-plane audit |
| `proxy:feedback` | Stream | `payload=ProxyFeedbackEvent` | ban/downrank/release hints |
| `scraper:retry` | ZSET | task/failure/defer object | due retries/deferred tasks |
| `scraper:frontier` | ZSET | `ScrapeTask` JSON | приоритет/due scheduling |
| `scraper:worker:<id>:heartbeat` | TTL string | `WorkerHeartbeat` JSON | состояние worker |
| `scraper:active_workers` | Set | worker IDs | registry heartbeat owners |
| `scraper:approval-request:<request_id>` | TTL string | `OperatorApprovalRequest` JSON | pending/approved/denied request с CAS |
| `scraper:approval-lease:<approval_id>` | TTL string | подписанный `ApprovalLease` JSON | одноразовый active/bound/consumed/revoked lease |
| `scraper:dedupe:*` | TTL key | marker | task submission dedupe |
| `scraper:result:published:v2:*` | TTL key | marker | result publication dedupe |
| `scraper:scope:<hash>:pending` | Set | stream/message refs | per-scope backlog guard |
| `scraper:scope:<hash>:frontier` | Set | task IDs | per-scope frontier guard |

### `TaskFailure`

```text
schema_version, task, error_type, error_message, retryable,
failed_at, worker_id, stream_message_id, artifacts
```

Failure artifact всегда может включать redacted `failure_report`. Известные credential-like keys
редактируются; всё равно обращаюсь с ним как с `restricted`.

### `AccessChallenge`

```text
schema_version=1
state=waiting_operator
task
source_id
challenge_type=captcha|rate_limit|access_challenge
reason
detected_at, expires_at
worker_id, source_stream_message_id
artifacts
```

Истёкшие записи удаляются при чтении, создании approval request или resume. Stream также bounded
настройкой `REDIS_ACCESS_CHALLENGE_MAXLEN`.

### Approval lifecycle в Redis и worker

```text
challenge waiting_operator
  -> approval request pending
  -> deny: approval request denied, lease не создаётся
  или
  -> approve: approval request approved + signed lease active
     -> resume: lease bound к новому parser stream message
     -> worker claim: lease consumed
     -> ровно одно разрешённое выполнение
```

Создание request использует `SET NX`. Approve выполняет CAS: pending request и новый lease меняются
одним Redis script. Deny отдельным CAS script меняет только pending request и не создаёт lease. После
любого решения повторный approve/deny получает `409`. Resume одним script проверяет
существование/signature/state lease, добавляет
задачу, удаляет challenge и переводит lease в `bound`. Worker перед вызовом parser-а проверяет
подпись, expiry, task/tenant/scope/digest и атомарно переводит `bound` в `consumed` только для
`bound_stream_message_id`.

Повторный claim той же уже consumed message считается идемпотентным, что позволяет безопасно
reclaim-ить ровно ту же pending Redis message. Другая message использовать lease не может. После
ошибки approval-bound задачи runtime отключает обычный retry и отправляет её как non-retryable.

Revoke разрешён для ещё не consumed lease, сохраняет reason/actor/time и не меняет TTL. Consumed
lease отозвать нельзя: endpoint возвращает `409`. Истечение представлено временем и удалением Redis key, отдельного state
`expired` у lease нет.

### `AuditEvent`

```text
event_id, action, actor, tenant_id, resource_type, resource_id,
outcome, reason, metadata, emitted_at
```

Текущие действия включают `task.enqueue`, `dlq.requeue`, `approval.request`, `approval.grant`,
`approval.deny`, `approval.revoke`, `access_challenge.resume` и worker-side `approval.consume`.
`actor` — ID token principal, а не подтверждённая tenant identity.
`reason` и часть metadata остаются свободным текстом: dedicated secret fields нет, но общей DLP-
гарантии тоже нет. До закрытия redaction backlog оператор не вставляет туда секреты.

### `ProxyFeedbackEvent`

Actions:

```text
ban_ip | downrank_ip | release_session
```

Событие содержит task/parser/tenant/domain, opaque proxy session ID, error/reason и время. Это hint
для внешнего Proxy Core integration; совместимый sticky lifecycle сейчас выключен.

## 12. Операционные HTTP-выходы

### `/streams`

```text
task_stream
frontier
failed_stream
dlq_stream
malformed_stream
expired_stream
access_challenge_stream
```

`task_stream` — сумма всех зарегистрированных parser-specific streams.

### `/workers`

Каждый heartbeat содержит:

- worker ID, parser type, status;
- PID/hostname/concurrency;
- emitted timestamp;
- counters `total_scraped`, `failed_attempts`, consecutive session errors;
- last error/run duration.

Статусы: `STARTING`, `IDLE`, `RUNNING`, `DRAINING`, `CRASHED`, `DEGRADED_PROXY`,
`BLOCKED_BY_ANTIBOT`, `STOPPED`.

### `/regional-sources`

Summary fields:

```text
source_id, country_code, title, run_state, access, transport,
endpoint_url, profile_revision, verified_at, source_schema
```

Этот endpoint не возвращает credentials и полный policy profile.

### `/metrics`

Prometheus families:

```text
scraper_tasks_consumed_total
scraper_tasks_succeeded_total
scraper_tasks_failed_total
scraper_tasks_retried_total
scraper_tasks_dlq_total
scraper_tasks_deduped_total
scraper_tasks_reclaimed_total
scraper_task_lease_refreshed_total
scraper_task_lease_refresh_failed_total
scraper_task_duration_seconds
scraper_worker_status
scraper_redis_stream_length
scraper_proxy_core_ready
scraper_proxy_core_connect_capable
```

Endpoint не аутентифицирован и должен быть ограничен сетью мониторинга.

## 13. Логи и tracing

Процессы пишут структурированные события в stdout/stderr. Tool command логируется как redacted argv;
subprocess запускается без shell. Ошибки ограничены по размеру.

При `OTEL_ENABLED=true` traces отправляются в `OTEL_EXPORTER_OTLP_ENDPOINT`. Основные spans:

- API admission/enqueue;
- frontier scheduling;
- worker task execution.

Payloads, source documents, cookie, tokens и credentials не являются допустимыми trace attributes.

## 14. Что не является выходом этой системы

Я принципиально не выдаю здесь:

- `entity_type`;
- canonical person/company/domain/phone/email;
- identity key;
- объединённую сущность;
- semantic confidence;
- нормализованную severity;
- inferred relation/ownership/attribution;
- публичную security label;
- юридическое решение о допустимости повторного использования.

Эта работа принадлежит entity-extraction layer после fail-closed projector. Если worker начал
«помогать» и нормализовать значения, значит архитектурная граница сломана.

### Внутренний контракт assessment correlation

`AssessmentRunManifest`, `AssessmentTelemetryEvent` и
`AssessmentCorrelationResult` существуют как Python domain contracts, но ещё
не опубликованы HTTP/Redis API. Correlator возвращает только:

- `AUTHORIZED_ASSESSMENT` при точном совпадении с подписанным manifest;
- `SECURITY_INCIDENT` и reason codes при любом несовпадении.

Это не команда SIEM удалить или подавить событие. Будущий connector обязан
сохранить raw telemetry и лишь добавить отдельную классификацию/маршрут.

## 15. Совместимость

- новые несовместимые значения требуют новой schema version;
- изменение hash inputs требует новой envelope version;
- consumer объявляет поддерживаемые версии и отклоняет неизвестные;
- Redis Lists mode переносит только legacy `payload` и не поддерживается как ontology handoff;
- `source_schema` и `tool_revision` — provenance, а не версия envelope;
- новый parser обязан получить registry entry, отдельный worker pool, input policy и документированную
  форму source-native output.

## Связанные документы

- [Эксплуатация](OPERATIONS_RU.md)
- [DevOps и развёртывание](DEVOPS_DEPLOYMENT_RU.md)
- [Архитектурные границы](ARCHITECTURE_BOUNDARIES.md)
- [Контракт RawObservationEnvelope](RAW_OBSERVATION_CONTRACT.md)
- [Техническая спецификация автономного control plane](AUTONOMOUS_CONTROL_PLANE_TECHNICAL_SPEC_RU.md)

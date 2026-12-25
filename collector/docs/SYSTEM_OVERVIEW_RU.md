# Общая документация системы

Статус: описание текущей реализации.  
Контракт передачи данных: `RawObservationEnvelope`, версия 1.  
Актуальный backlog: [`../TODO_RU.md`](../TODO_RU.md).

## Зачем я написал эту прослойку

Я написал эту систему как первый слой сбора данных. Она принимает разрешённую
задачу, выбирает строго зарегистрированный worker, проверяет цель и сетевой маршрут,
запускает парсер или recon/OSINT-инструмент в ограниченном контуре и публикует ровно
то, что вернул источник. Нормализацию людей, компаний, адресов, доменов и связей я
сознательно сюда не засовываю.

Если совсем прямо: эта прослойка нужна, чтобы не дать случайному payload превратиться в
произвольную shell-команду, несанкционированный скан или незаметную потерю исходных
данных. Законность и договор всё равно обеспечивает оператор; технические ограждения
не заменяют полномочия.

## Место в общей системе

```text
Оператор / авторизованный клиент
              |
              | ScrapeTask через control API
              v
  +-----------------------------------------+
  | Этот репозиторий: слой сбора       |
  | admission -> frontier -> worker pools   |
  | retry/DLQ -> audit -> artifacts         |
  +-----------------------------------------+
       | HTTP(S)                  | direct/raw только по scope
       v                          v
 Agentic Proxy Core         целевые источники
   (read-only)              и сканируемые сети
       |
       +--------------------------+
                                  |
                                  v
            RawObservationEnvelope + ArtifactRef
                                  |
                                  v
             проект извлечения сущностей
       projector -> RawDocument -> normalization/resolution
```

Слой сбора не импортирует код Proxy Core или проекта извлечения сущностей. Между ними
остаются процессная и контрактная границы. Права записи в соседний репозиторий не меняют эту
архитектурную границу.

## Что этот репозиторий делает

### Control API

`src/scraper_orchestration/api/app.py` принимает `ScrapeTask`, проверяет bearer-token и его scope,
валидирует `parser_type`, цель, разрешённый proxy endpoint и admission limits. При отсутствии
настроенных API-токенов защищённые endpoint-ы возвращают `503`, а не открывают анонимный
доступ.

Для припаркованных challenge уже есть отдельный approval flow: запрос разрешения,
просмотр, одобрение или явный deny, просмотр/отзыв lease и resume. Route-ы требуют отдельные
scope `challenges:request-approval`, `approvals:read`, `approvals:approve`, `approvals:deny`,
`approvals:revoke` и `challenges:resume`. Если `APPROVAL_SIGNING_KEY` не настроен, выдача и
применение approval закрыты с `503`.

Request хранит fingerprint token principal в `requested_by`. Endpoint approve сравнивает его с
principal текущего bearer-токена и отвергает совпадение как `approval_self_approval_forbidden`.
Это запрет self-approval на уровне токена, а не проверка человеческой личности и не полноценная
гарантия two-person approval.

### Frontier и scheduler

Control API кладёт задачу в Redis sorted set `scraper:frontier`. `frontier-scheduler` перемещает созревшие
задачи в `scraper:tasks:<parser_type>`, сохраняя приоритет. Истёкший `deadline_at` уводит задачу в
`scraper:expired`.

### Worker pools

Каждый pool жёстко привязан к одному `PARSER_TYPE` и своему Redis Stream. Поэтому worker одного типа не
утащит чужую задачу. `PARSER_REGISTRY` — единственный каталог исполняемых адаптеров. Наличие кода в
`tools/` не делает инструмент активным.

`ToolInvocationWorker` не запускает shell: adapter собирает argv из разрешённых полей. На задачу
создаётся временный каталог, stdout/stderr ограничены, timeout завершает всю группу процессов.
Heavy worker дополнительно собирает только allow-listed regular files, не ходит по symlink-ам и переносит
артефакты до удаления workdir.

Если resumed task несёт `ApprovalBinding`, runtime до запуска worker-а повторно получает lease,
проверяет HMAC, TTL, state, tenant, capability, target scope и digest задачи, а затем атомарно погашает
lease. Невалидная привязка уходит в DLQ как non-retryable ошибка; guarded worker не запускается.

### Надёжность

Я не ACK-аю входную задачу, пока результат не опубликован. Retryable-ошибки попадают в
`scraper:retry`, исчерпанные — в `scraper:dlq`, невалидные queue messages — в `scraper:malformed`. Worker продлевает
lease долгой задачи, умеет забирать брошенные pending messages и переподключаться к Redis с backoff.

Admission ограничивает общий backlog и backlog одной цели. Circuit breaker и rate limiter используют
необратимый `authorization_scope`, а не произвольную строку из payload.

### Артефакты

Артефакт имеет роль, URI, media type, размер, исходный размер, SHA-256, признак усечения и
чувствительность. Успешный heavy-output не обрезается молча: превышение лимита завершает
задачу с ошибкой. Для development есть local backend; production должен использовать tenant-aware S3-compatible
хранилище или изолированные PVC. URI сам по себе не является доказательством: consumer должен
проверить SHA-256.

### Наблюдаемость и аудит

Control-plane действия пишутся в `scraper:audit`. Approval flow публикует `approval.request`,
`approval.grant`, `approval.deny`, `access_challenge.resume`, `approval.revoke` и
`approval.consume`. Запрещённая попытка self-approval публикует rejected `approval.grant` с reason
`approval_self_approval_forbidden`. Worker heartbeats хранятся в Redis по worker ID.
Prometheus-метрики отдаются через `/metrics`. OpenTelemetry по умолчанию выключен и включается
настройками `OTEL_*`. Известные task secrets и proxy credentials редактируются в tool errors и
failure reports, но общей structured-redaction гарантии для всех parser-ов пока нет. Текущий Redis
audit ещё не WORM и не hash-chain.

## Главные контракты

### `ScrapeTask`

Это строгий вход с `extra="forbid"`. Он несёт:

- `task_id`, `parser_type` и `target_url`;
- `tenant_id`, опциональные `project_id` и `campaign_id`;
- priority, attempts, deadline и dedupe key;
- proxy mode/session reference;
- опциональную несекретную `ApprovalBinding` для одного resumed message;
- headers и adapter-specific `payload`.

Текущий `tenant_id` задаёт вызывающий клиент, а token scope пока не привязан к tenant. Это известный
пробел и один из первых пунктов backlog. Ещё один честный пробел: `ScrapeTask.payload` остаётся
JSON-словарём, а не `SecretRef` data plane. Конкретные adapter-ы проверяют используемые поля, но общий
контракт пока технически не запрещает caller-у положить secret под произвольным ключом. Делать так
нельзя: task сохраняется в Redis; нужен будущий secret broker и отдельные leakage-тесты.

### `ScrapedRecord` и `RawObservationEnvelope`

`ScrapedRecord` — переходный legacy-контракт. `RawObservationEnvelope` — стабильная граница версии 1.
Она содержит source-native `raw_data`, параметры сбора без секретов, provenance, ссылки на артефакты,
чувствительность, retention и content identity. `normalization_state` в версии 1 всегда равен `raw`.

В Redis Streams оба JSON пишутся в одной атомарной записи:

```text
payload      = ScrapedRecord
observation  = RawObservationEnvelope
```

Режим Redis Lists передаёт только legacy `payload` и не подходит для потока в онтологию.

### `AccessChallenge`

Сейчас он имеет только состояние `waiting_operator` и типы `captcha`, `rate_limit`, `access_challenge`.
Паркуемая задача хранит bounded restricted artifacts и TTL. Возобновление теперь требует
HMAC-подписанный `ApprovalLease`; старое boolean-подтверждение API отвергает. Approval/resume body не
имеют полей cookie/CAPTCHA-token/OTP и запрещают undeclared fields, но свободные `purpose`/`reason`
ещё не имеют content-DLP.

`OperatorApprovalRequest` привязан к challenge message, task, tenant, capability, target scope, digest, цели и TTL.
`ApprovalLease` добавляет approver, policy version, issuance/expiry, `max_uses=1` и HMAC-SHA-256. Redis Lua CAS
атомарно делает `active -> bound` вместе с requeue, а worker перед запуском делает `bound -> consumed`.
Pending request можно атомарно перевести в `denied` через endpoint со scope `approvals:deny`;
причина, token principal и время отказа остаются в request и audit, lease при этом не создаётся.
Подробный контракт описан в [`SECURITY_CONTROL_PLANE_RU.md`](SECURITY_CONTROL_PLANE_RU.md).

### `AssessmentRunManifest` и zero-touch correlation

В коде появился первый runtime-контракт low-noise assessment:
`core/assessment.py` задаёт строгий подписанный manifest запуска и fail-closed
корреляцию security event. Событие получает `AUTHORIZED_ASSESSMENT` только при
одновременном совпадении подписи, tenant, revocation epoch, временного окна,
approved egress identity, telemetry class, target scope и event budget.
Пользовательский `claimed_run_id` сам по себе ничего не разрешает.

Текущая подпись — HMAC baseline по той же причине, что у approval v1; production
должен заменить issuer на асимметричный KMS/HSM signer. HTTP endpoint, Redis
persistence и SIEM/SOAR connector пока не реализованы. Raw security telemetry
этот контракт не удаляет и не подавляет.

## Границы ответственности

### Этот репозиторий владеет

- admission, target allow-list и маршрутизацией задач;
- каталогом адаптеров и строгими task payload;
- процессными лимитами, retry, DLQ, cancellation на timeout и backpressure;
- проверкой разрешённых целей и proxy endpoint;
- структурным декодированием без смены смысла данных;
- `RawObservationEnvelope`, provenance и artifact manifests;
- операционным audit и metrics.

### Этот репозиторий не владеет

- поиском и ротацией прокси внутри Proxy Core;
- онтологией, entity resolution и фактовым хранилищем;
- изменением upstream-кода в `tools/`;
- secret data plane для сырых cookie, OTP, CAPTCHA-ответов и API secrets;
- самостоятельным определением юридических полномочий.

### Agentic Proxy Core — только чтение

Я считаю Proxy Core внешней инфраструктурой. Из этого репозитория нельзя патчить, копировать
или вендорить его исходники. Допустимые контакты:

- forward HTTP proxy на `PROXY_CORE_URL`;
- read-only management API на `PROXY_CORE_MANAGEMENT_URL`;
- `/ready`, `/stats` и `/metrics`;
- возврат `proxy:feedback`, если это поддержано конкретным deployment.

Текущая проверенная версия не обещает SOCKS и совместимый sticky-session lifecycle. Поэтому
`PROXY_SESSION_INTEGRATION_ENABLED=false` по умолчанию. SOCKS, если он нужен, должен давать отдельный одобренный
оператором endpoint.

### Upstream в `tools/` — только чтение

`tools/` содержит pinned source trees сторонних проектов. Я не исправляю их из этой прослойки. Обходной
код, policy и адаптеры живут в `src/`, сборочные изменения — в `docker/`. Конкретная версия, license и
сетевой контракт хранятся в `tools/tools.lock.json`.

Наличие source tree — не разрешение на запуск. Axiom, reconFTW и GitDorker остаются source-only quarantine.

### Слой извлечения сущностей — отдельный consumer

Я передаю ему `observation`, а не готовую сущность. Его projector сам выбирает точную versioned mapping,
проверяет tenant/policy, retention и artifact hashes, а затем создаёт `RawDocument`. В нём должны жить:

- выбор entity type;
- канонизация URLs, доменов, IP, имён, телефонов и дат;
- field-level confidence;
- entity resolution, merges и identity keys;
- вывод связей, graph projection и persistence фактов.

Этот репозиторий не должен импортировать его ontology models, а entity layer не должен запускать сканеры.

## Что сейчас умеет система

### Зарегистрированные адаптеры

| Группа | Parser types |
| --- | --- |
| Официальные/региональные источники | `regional_source` |
| Браузерный сбор | `company_profile`, `gowitness_capture` |
| Username OSINT | `sherlock_lookup`, `maigret_lookup` |
| Account/contact OSINT | `holehe_email_lookup`, `ignorant_phone_lookup`, `toutatis_instagram_lookup` |
| HTTP/recon | `spiderfoot_scan`, `nuclei_scan`, `bbot_scan`, `nettacker_scan`, `photon_crawl`, `favfreak_favicon_scan` |
| DNS/домены | `amass_enum` |
| Сетевое обнаружение | `masscan_scan`, `zmap_scan`, `zgrab2_grab` |
| Секреты в репозиториях | `trufflehog_repository_scan` |
| Операционная read model | `ivre_query` |

Реестр кода содержит 20 parser types. Не все они должны быть включены в одном deployment: Compose-
профили и Helm worker pools оставляют активацию оператору.

### Региональные источники

Каталог охватывает AF, AM, AZ, BY, GE, IR, KG, KZ, MD, TJ, UA и UZ. Профиль запускается только если в нём есть
точный HTTPS endpoint, method, query allow-list, лимит ответа, access contract и свежее подтверждение. Все
остальные режимы — `source_only`, `manual` или `quarantined`. Главная страница сайта не считается API.

Текущий worker строго проверяет TLS, переходит не более чем по одному одобренному redirect, ограничивает
размер ответа и делает только структурный JSON/NDJSON/CSV decode. Профили и паспорта источников описаны
в [`country_targets/`](country_targets/README.md).

### IVRE

IVRE работает только как опциональная query-only read model. Я не гоню scanner output через `scan2db`/`db2view` в
основном потоке: иначе получатся два конкурирующих слоя нормализации. Встроенная DuckDB пуста; для
запуска нужна заранее наполненная read model или внешний read-only IVRE.

## Чего пока нет

Я не называю roadmap-идею реализованной функцией. В текущем коде нет:

- tenant-bound actor identity и доверенного policy decision ID;
- привязки token principal к человеку, полноценного two-person approval и tenant membership;
- асимметричной/KMS-подписи, key ID, online rotation и разделения signer/verifier;
- WORM/hash-chain audit, глобального kill switch и отзыва уже consumed/running action;
- secret broker и одноразовых `SecretRef`;
- пулов account/cookie/token leases;
- автоматического CAPTCHA solver;
- получения OTP или MFA-секретов через control API;
- browser profile catalog и воспроизводимой WAF test matrix;
- смены proxy после `403`/CAPTCHA;
- произвольных shell-команд, URL, CLI flags, Nuclei templates и BBOT modules из task;
- полного scan authorization object с contract ID, exclusions, PPS, time window и kill switch;
- per-source trust bundle/SPKI exception control plane;
- производственной multi-tenant artifact ACL в local backend;
- запущенных Axiom/reconFTW drivers.
- production `AssessmentRun` issuer/store, KMS-подписи и SIEM/SOAR correlation
  connector; сейчас реализованы только строгий domain contract, signer baseline
  и чистая fail-closed функция корреляции;
- механизма скрытия активных проверок от security controls; вместо него целевая
  архитектура использует подписанный run manifest и автоматическую маркировку
  совпавших событий без удаления raw telemetry.

Эти пункты стоят в backlog, а не маскируются флагом `experimental`.

## Как течёт одна задача

1. Клиент отправляет `POST /tasks` с bearer-token.
2. API проверяет Pydantic-контракт, parser registration, regional profile, target authorization, proxy policy и admission.
3. Задача попадает в frontier; duplicate по `tenant + parser + dedupe_key` не добавляется повторно.
4. Scheduler перемещает её в parser-specific stream.
5. Worker повторно проверяет цель и proxy policy, а затем запускает adapter.
6. При CAPTCHA/WAF/rate-limit challenge worker пишет bounded artifact, атомарно паркует task и ACK-ает working message.
7. Для resume один token principal создаёт `OperatorApprovalRequest`, а другой principal либо
   одобряет его и получает короткий HMAC-подписанный lease, либо явно переводит request в `denied`.
   Совпадающий requester/approver fingerprint API отвергает, но человеческую личность не проверяет.
8. Resume атомарно привязывает lease к новому stream message; worker погашает его до повторного запуска adapter.
9. При успехе output сначала валидируется и сохраняются артефакты.
10. `payload` и `observation` атомарно записываются в `scraped:validated`.
11. Только после этого worker ACK-ает входное message.
12. Downstream projector проверяет `observation` и создаёт `RawDocument` либо карантин.

## Режим challenge/parking

Текущая цепочка:

```text
challenge -> bounded restricted evidence -> parking
          -> OperatorApprovalRequest(pending)
             |-> denied + approval.deny audit (terminal, no lease)
             `-> HMAC ApprovalLease(active)
                 -> CAS bind + requeue (bound)
                 -> worker claim (consumed)
                 -> bounded execution | fail closed
```

Текущая capability — только `challenge.resume`; это ещё не универсальный policy engine. В approval
контрактах нет dedicated secret fields, а undeclared поля дают `422`. Однако произвольный текст и
общий `ScrapeTask.payload` ещё не защищены полноценным DLP, поэтому сырой cookie, OTP и CAPTCHA-token
оператор туда не кладёт. Для них нужен `SecretRef`/secret broker.

## Модель развёртывания

Для локальной разработки есть Docker Compose:

- `docker-compose.yml` — Redis, API, scheduler, браузерный и regional worker;
- `docker-compose.tools.yml` — opt-in профили внешних инструментов;
- `docker-compose.test.yml` — изолированный Redis для integration tests.

Для Kubernetes есть reference manifests в `deploy/k8s/` и Helm chart в
`deploy/helm/scraper-orchestration/`. Worker pools делятся на `micro`, `heavy`, `meta` и `raw-privileged`.
Raw pool требует отдельного Linux-узла, явного acknowledgement, сетевых ACL и разрешённых capabilities.

`APPROVAL_SIGNING_KEY` подаётся из Kubernetes Secret в control API и worker pools. Reference manifests
подключают его к API, Camoufox и regional worker; Helm подключает один общий secret key к API и ко всем
worker pools. TTL запроса и lease задаются `APPROVAL_REQUEST_TTL_SECONDS` и `APPROVAL_LEASE_MAX_TTL_SECONDS`.
Это рабочая HMAC-схема, но пока не KMS и не асимметричное разделение signer/verifier.

Точная инструкция запуска и production-требования должны жить в отдельных runbook и DevOps-документах;
этот файл объясняет систему, а не заменяет операционный runbook.

## Правила, которые я не разрешаю ломать

1. Активная цель запрещена, пока не вложена в allow-list; пустой allow-list запрещает всё.
2. Worker повторяет security-проверки API; Redis не является доверенным bypass-каналом.
3. Одна task имеет одну execution target; список разбивается на отдельные задачи.
4. Worker не нормализует семантику и не создаёт entity ID.
5. Секреты передаются как ссылки/аренды, а не как текст в task или observation.
6. Upstream в `tools/` и Proxy Core не изменяются из этого репозитория.
7. Артефакт проверяется по hash, а не по доверию к URI.
8. `authorization_scope` — operational guard key, а не юридическое доказательство согласия.
9. `403`, CAPTCHA и MFA не запускают незаметную смену аккаунта, fingerprint или юрисдикцию proxy.
10. Approval привязан к одному task digest и stream message; он не превращается в общий bypass-token.
11. Requester token principal не может approve собственный request; разные токены сами по себе не
    доказывают разных людей и не заменяют внешний identity/governance-контур.
12. Любая новая capability сначала становится policy и тестами, и только потом кнопкой в API.

## Карта документации

- [`README.md`](README.md) — оглавление всей документации;
- [`../README.md`](../README.md) — краткий вход в репозиторий;
- [`SECURITY_CONTROL_PLANE_RU.md`](SECURITY_CONTROL_PLANE_RU.md) — точный approval/challenge state machine и его ограничения;
- [`ARCHITECTURE_BOUNDARIES.md`](ARCHITECTURE_BOUNDARIES.md) — жёсткая граница acquisition/entity;
- [`RAW_OBSERVATION_CONTRACT.md`](RAW_OBSERVATION_CONTRACT.md) — точный wire-контрак;
- [`TOOL_EVALUATION_CIS_ME.md`](TOOL_EVALUATION_CIS_ME.md) — решения по инструментам;
- [`country_targets/README.md`](country_targets/README.md) — региональные паспорта источников;
- [`../tools/README.md`](../tools/README.md) — pinned upstream inventory;
- [`../TODO_RU.md`](../TODO_RU.md) — план доработки с критериями готовности.

# Архитектурные границы

Статус: граница принята. Отдельный репозиторий извлечения сущностей уже владеет
реализованным проектором, который закрывается с отказом (fail closed), и
остаётся вне графа зависимостей времени исполнения этого пакета.

## Решение

В этом репозитории я получаю данные и сохраняю исходные доказательства. Я не
создаю здесь канонические сущности.

Целевой поток выглядит так:

```text
authorized task
  -> isolated parser/tool invocation
  -> source-preserving structural decode
  -> RawObservationEnvelope + immutable artifacts
  -> downstream anti-corruption projector (implemented, fail closed)
  -> ontology RawDocument
  -> cleaning, extraction, normalization, entity resolution and fact storage
```

`RawObservationEnvelope` — стабильная граница, которой владеет этот репозиторий.
Она определена в `src/scraper_orchestration/core/contracts.py`. Слой сущностей
не должен импортировать адаптеры парсеров, а workers парсеров не должны
импортировать ontology-cleaners или модели сущностей.

## Разделение ответственности

### Слой парсеров и оркестрации

Этот репозиторий отвечает за:

- admission control, авторизацию целей и планирование с учётом tenant;
- proxy-policy, изоляцию процессов, deadlines, ограничения ресурсов и отмену;
- запуск source-native CLI без shell;
- ограниченный сбор stdout/stderr и структурное декодирование с сохранением
  исходного представления;
- retry на уровне задачи, дедупликацию, DLQ и операционный backpressure;
- provenance версии инструмента, сетевого пути, trace и способа получения;
- сбор неизменяемых артефактов с размером, SHA-256, признаком усечения и
  sensitivity metadata;
- публикацию версионированного конверта сырого наблюдения.

Дедупликация задач и результатов здесь решает проблему исполнения. Её
ЗАПРЕЩЕНО путать с дедупликацией сущностей.

### Слой извлечения сущностей

Downstream-слой отвечает за:

- выбор ontology schema для наблюдения;
- извлечение полей из source-native записей и документов;
- канонизацию URL, доменов, IP-адресов, имён, телефонов, email, дат и
  идентификаторов;
- валидацию и confidence отдельных полей;
- построение identity keys и entity resolution между источниками;
- слияние, вытеснение и ревью фактов;
- вывод связей, graph projection и семантическое обогащение;
- фрагментацию доказательств, citation anchors и нормализованное хранение.

Такое разделение совпадает с downstream-реализацией: её `RawDocument` поступает
в `OntologyDrivenCleaner`, затем в resolution и append-only fact path.
Файлы границы в соседнем репозитории извлечения сущностей:
`ontology_engine/ingestion/raw_observation.py`,
`ontology_engine/ingestion/redis_bridge.py`, `ontology_engine/documents.py` и
`ontology_engine/fact_pipeline.py`.

Эти пути описывают текущий локальный контракт. У этого репозитория нет runtime-
или source-code import dependency на соседнее дерево.

## Структурные преобразования и семантическая нормализация

Workers могут выполнять только преобразования, необходимые для безопасной
передачи и сохранения нативного вывода инструмента.

| Разрешено в этом репозитории | Запрещено в этом репозитории |
| --- | --- |
| Декодировать bytes с явно указанной кодировкой | Приводить semantic values к нижнему регистру или канонической форме |
| Удалять ANSI/control decoration терминала после сохранения сырого артефакта | Переименовывать исходные поля в каноническую ontology |
| Разбирать JSON, JSONL или CSV без изменения смысла исходных полей | Объединять порты, hosts, accounts, services или findings |
| Делить нативный поток записей на атомарные нативные наблюдения | Дедуплицировать сущности между наблюдениями или источниками |
| Проверять синтаксис, bounds и заявленную source schema | Строить identity keys или выполнять fuzzy matching сущностей |
| Канонизировать только execution target для авторизации и безопасного argv | Переписывать нативные записи в канонические значения сущностей |
| Редактировать credentials в логах и transport diagnostics | Назначать semantic confidence или normalized severity |
| Хешировать bytes и каноническую сериализацию конверта | Выводить связи, владение или attribution |
| Создавать manifests и counts артефактов | Обогащать GeoIP, technology или vulnerability taxonomies |

Если преобразование меняет смысл значения, а не способ его безопасной
передачи, этой хрени здесь не место — она относится к downstream-слою.
Поэтому `ToolInvocationWorker.parse_output()` выполняет структурное
декодирование, как зафиксировано в
`src/scraper_orchestration/worker/tool_base.py`, несмотря на исторический термин
parser.

## Граница потока и намеренный антикоррупционный шаг

`RedisOutputQueue` публикует успешный `ScrapedRecord` одной записью Redis
Streams с двумя полями:

- `payload`: JSON устаревшего контракта `ScrapedRecord`;
- `observation`: JSON нового `RawObservationEnvelope`.

Обе формы добавляются атомарно. Реализация находится в
`src/scraper_orchestration/transport/redis_queue.py`.

Поле намеренно называется `observation`, а не `data`. Ontology worker трактует
поле `data` как строгий `RawDocument`, поэтому только projector bridge вправе
переименовать это поле. Две модели намеренно не wire-compatible:

- ontology `RawDocument` требует `entity_type`, а сырое наблюдение намеренно его
  не угадывает;
- ontology `RawDocument` получает tenant, project, campaign, sensitivity,
  retention и artifact context только через созданный проектором
  `RawSourceContext`;
- текущие ontology schemas пока не покрывают все типы recon/OSINT-наблюдений;
- входы её content hash отличаются от observation identity этого репозитория;
- её evidence store сохраняет manifest/context, но mapping со ссылками на
  артефакты всё ещё требует внедрённого проверяющего bytes/hash компонента.

Режим Redis Lists остаётся устаревшим transport результатов и переносит только
`payload`. Его ЗАПРЕЩЕНО использовать как handoff в ontology.

## Проектор RawDocument: правила отказа по умолчанию

Проектор — anti-corruption-компонент, а не helper worker. Он работает между
stream `observation` и отдельным входным stream ontology. Он вправе записать
ontology-поле `data` только после выполнения всех условий:

1. Версия schema конверта поддерживается.
2. Tenant context и authorization context присутствуют и валидны.
3. Явный версионированный mapping выбирает существующий ontology `entity_type`.
   Workers парсеров не вправе его выводить.
4. Для sensitivity, retention и downstream security labels существует
   утверждённый mapping. Назначать чувствительным записям public по умолчанию
   ЗАПРЕЩЕНО.
5. Каждый указанный артефакт доступен этому tenant, а его сохранённые bytes
   соответствуют `sha256`; усечённые артефакты явно признаются неполными.
6. Mapping поддерживает указанную source schema/tool revision.
7. Доступен стабильный идентификатор исходной записи. Одного изменчивого UUID
   задачи недостаточно для идемпотентности между запусками.
8. Проектор способен сохранить provenance, не помещая секреты в Redis, логи или
   ontology-поля.

Провал любой проверки отправляет запись в quarantine stream проектора вместе с
reason code. Проектор ОБЯЗАН НЕ терять context молча, не выдумывать entity type,
не ослаблять sensitivity и не публиковать частично сопоставленный
`RawDocument`.

Реализация находится downstream в `RawObservationProjector` и
`RedisRawObservationBridge`. Bridge публикует все производные документы и
выполняет ACK наблюдения одной Redis-транзакцией, а брошенные pending entries
возвращает через `XAUTOCLAIM` после ограниченного idle lease. В каталоге mapping
нет активных региональных mappings, пока source-native fixtures, entity schemas
и интеграция tenant policy не пройдут ревью. `observation` остаётся единственным
wire integration promise этого репозитория.

## Инварианты многопользовательской изоляции, безопасности и артефактов

- Tenant, project и campaign scope передаются с каждым наблюдением и
  артефактом.
- `authorization_scope` — необратимый guard token вида `v1-<sha256>`, который
  используется для учёта backlog, rate limit и circuit breaker. Worker вычисляет
  его после авторизации цели; callers не могут передать его самостоятельно.
- `observation_id` и `content_hash` — content identities, а не authorization
  identities. Одинаковый контент может иметь одинаковый ID у разных tenants;
  проверки доступа ОБЯЗАНЫ всегда учитывать scope конверта.
- Guard token не является подписанной квитанцией авторизации. Проектору всё ещё
  нужны независимо доверенные tenant policy/version и actor evidence; выводить
  consent только из этого token ЗАПРЕЩЕНО.
- Control plane операторского подтверждения уже реализован: он создаёт
  `OperatorApprovalRequest`, после явного решения выдаёт подписанный HMAC-SHA256
  `ApprovalLease`, связывает его с точными tenant, task digest, target scope и
  capability, а затем атомарно переводит одноразовый lease через состояния
  `active -> bound -> consumed`. Lease имеет TTL, `max_uses=1`, может быть
  отозван и повторно проверяется worker перед исполнением.
- `ApprovalLease` разрешает только ограниченное control-plane действие. Он не
  является секретом, не переносит CAPTCHA answer, cookie, MFA code или
  credential и не заменяет downstream authorization evidence.
- `SecretRef`, secret broker и leases учётных данных пока только запланированы.
  До их реализации API не должен принимать CAPTCHA answers, cookie, MFA codes
  или credentials, а worker не должен получать их через task payload.
- `sensitivity` принимает `internal` или `restricted`. Outputs, которые могут
  содержать credentials, personal identifiers или private repository data,
  ОБЯЗАНЫ иметь `restricted`; значение по умолчанию не является решением о
  классификации.
- `retention_until` должен соблюдаться и retention stream, и lifecycle policy
  артефактов. Null не разрешает бессрочное хранение.
- Успешные артефакты heavy tools никогда не усекаются молча. Failure diagnostics
  допускается усечь только тогда, когда manifest содержит
  `original_size_bytes` и `truncated=true`.
- `sha256` покрывает фактически сохранённые bytes. Consumers ОБЯЗАНЫ проверить
  его до parsing. Сам по себе artifact URI никогда не считается
  доказательством.
- Секреты не являются observation data. Tool credentials ЗАПРЕЩЕНО помещать в
  `raw_data`, provenance, команды, логи или failure reports. После реализации
  secret broker они должны передаваться только через ограниченные
  references/leases.

Поведение артефактов реализовано в
`src/scraper_orchestration/storage/artifacts.py`; artifact-first исполнение
heavy tools расширяет тот же bounded process runner через
`src/scraper_orchestration/worker/heavy.py`.

## Метаинструменты: Axiom и reconFTW

Axiom и reconFTW — вложенные orchestrators, а не обычные одноразовые parser
binaries. Их upstream source trees могут быть закреплены в `tools/`, но оба
инструмента находятся в quarantine: наличие исходников не регистрирует
production parser и не включает Compose profile.

Неизменяемая transition model и Redis CAS/idempotency/due-scheduling store уже
находятся в `core/meta_runs.py` и `transport/meta_runs.py`. Это надёжный
фундамент, а не разрешение запускать любой framework: provider drivers,
credential leases, teardown finalizers и reconciliation намеренно отсутствуют.

Для включения любого из них нужна durable state machine как минимум с такими
состояниями:

```text
REQUESTED -> AUTHORIZED -> PROVISIONING -> RUNNING -> COLLECTING
          -> SUCCEEDED | FAILED | CANCELLING -> CANCELLED | EXPIRED
```

Обязательные controls:

- durable external run ID и idempotency key;
- desired/observed state, attempt, next-poll time и last error;
- короткие initiate/poll/collect tasks вместо worker lease, удерживаемого часами;
- restart reconciliation и очистка orphan resources;
- явный cloud budget, максимальное число instances/runtime и concurrency quota;
- credential references с короткими leases и отзывом;
- cancellation, expiry и компенсирующий teardown;
- ограниченный сбор артефактов и тот же контракт raw observation;
- audit events для provisioning, spend decisions и teardown.

Detached `tmux`, фоновые subprocesses и in-memory polling state неприемлемы.
Axiom/reconFTW остаются в quarantine, пока вокруг durable state foundation не
будут реализованы provider-specific budget enforcement, cancellation/cleanup,
credential leasing и recovery tests.

## ADR: роль IVRE

Решение: оставить IVRE опциональной query-only внешней operational read model.
Она не является source of truth, стандартным ingestion path или normalization
engine.

### Контекст

IVRE умеет принимать результаты уже интегрированных здесь сканеров и строить
сводное представление host `view`. Это напрямую пересекается с нормализацией,
разрешением сущностей и проекцией фактов нижестоящего слоя. Если сделать оба
хранилища авторитетными, появятся конфликтующие правила слияния и потеряется
прозрачность происхождения данных.

Текущий репозиторий уже соблюдает нужную изоляцию:

- `src/scraper_orchestration/parsers/ivre_query.py` предоставляет read-only
  queries;
- `docker-compose.tools.yml` помещает worker за опциональный profile `ivre`;
- `docker/tools/ivre.conf` использует изолированную встроенную database и явно
  не добавляет ещё один source of truth по умолчанию.

### Последствия

- Scanner-native outputs Masscan, ZMap, ZGrab2, Nuclei и других инструментов по
  умолчанию поступают прямо в `RawObservationEnvelope`.
- Ни один primary path не запускает IVRE `scan2db`/`db2view` перед слоем
  сущностей.
- Существующие установки IVRE можно опрашивать для analyst workflows или
  импортировать через source adapter. Для доказательств предпочтительны
  source records `scancli`.
- Встроенный profile работает по модели BYO read model: его изолированный
  DuckDB стартует пустым, а ingestion path `scan2db`/`db2view` намеренно
  отсутствует. Оператор ОБЯЗАН смонтировать заранее заполненную совместимую
  database/config либо направить query worker на существующий read-only IVRE
  deployment.
- Output IVRE `view` помечается как derived/consolidated provenance. Его
  ЗАПРЕЩЕНО разрешать вместе с составляющими raw records так, будто это
  независимое доказательство.
- Общие модели host, service, certificate, DNS и finding принадлежат слою
  извлечения сущностей. Они реализуются из platform contracts, а не копированием
  кода IVRE.
- Код IVRE не переносится в repository сущностей. Process boundary не даёт
  возникнуть жёсткой связи и сохраняет границу upstream-лицензии
  GPL-3.0-or-later.

Так оператор получает IVRE там, где полезны её UI сетевой картографии и
существующая database, и не платит за вторую каноническую ontology — я именно
для этого и отделил эту поеботу от основного data path.

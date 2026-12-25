# Контракт сырого наблюдения

Статус: версия схемы 1, владелец — слой парсеров и оркестрации.

Каноническая реализация — `RawObservationEnvelope` в
`src/scraper_orchestration/core/contracts.py`. Этот документ определяет смысл
полей и правила handoff. Это не ontology entity schema.

## Назначение

Конверт сохраняет ровно то, что наблюдал parser или recon/OSINT tool, и несёт
достаточный execution, tenant, security и artifact context для downstream-
проектора. Так я не даю parser-specific структурам протечь в канонические модели
сущностей, а построению `RawDocument` — выбросить context получения данных.

У каждого конверта `normalization_state="raw"`. Schema version 1 не определяет
других состояний нормализации, потому что этот репозиторий не уполномочен
создавать нормализованные сущности.

## Поля версии 1

| Поле | Обязательность | Значение |
| --- | --- | --- |
| `schema_version` | да | Версия schema конверта; сейчас `1`. |
| `observation_id` | вычисляется | `sha256:<content_hash>`, если значение не передано явно. |
| `task_id` | да | Запуск orchestration, создавший наблюдение. |
| `parser_type` | да | Зарегистрированный source adapter, а не ontology entity type. |
| `tenant_id` | да | Основной scope авторизации и изоляции. |
| `project_id` | нет | Scope проекта внутри tenant. |
| `campaign_id` | нет | Группировка campaign/run внутри tenant. |
| `authorization_scope` | нет | Вычисленный worker guard token цели; не подписанная квитанция consent. |
| `correlation_id` | нет | Значение trace/correlation между сервисами. |
| `source_url` | да | Авторизованный acquisition target/source locator. |
| `observed_at` | да | Время завершения наблюдения этим слоем. |
| `raw_data` | да | Структурно декодированный source-native payload. |
| `acquisition_parameters` | да | Allow-listed query/coverage parameters без секретов. |
| `source_media_type` | да | Media type представленного нативного payload. |
| `source_schema` | нет | Идентификатор нативной schema/version инструмента, если известен. |
| `normalization_state` | да | Всегда `raw` в version 1. |
| `tool_revision` | нет | Закреплённый upstream commit/version, использованный адаптером. |
| `tool_image_digest` | нет | Неизменяемый digest runtime image, если его передал deployment. |
| `sensitivity` | да | `internal` или `restricted`. |
| `retention_until` | нет | Верхняя граница retention; null требует внешней policy. |
| `artifacts` | да | Ноль или больше ссылок на неизменяемые артефакты. |
| `provenance` | да | Execution metadata с сохранением источника; никогда не секреты. |
| `content_hash` | вычисляется | Детерминированная content identity этого конверта. |

Pydantic запрещает неизвестные top-level поля. Новая top-level concern требует
нового поля контракта, а при несовместимости — новой schema version; прятать её
в `raw_data` ЗАПРЕЩЕНО.

## Пример

```json
{
  "schema_version": 1,
  "observation_id": "sha256:2b6c...64-hex-digits...",
  "task_id": "9f61d729-b9a8-4b9b-bffa-dc3f8523d4cf",
  "parser_type": "nuclei_scan",
  "tenant_id": "tenant-a",
  "project_id": "external-attack-surface",
  "campaign_id": "weekly-2026-07-14",
  "authorization_scope": "v1-0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "correlation_id": "trace-01",
  "source_url": "https://example.test/",
  "observed_at": "2026-07-14T12:00:00Z",
  "raw_data": {
    "records": [
      {
        "template-id": "source-native-template-id",
        "matched-at": "https://example.test/path",
        "type": "http"
      }
    ]
  },
  "acquisition_parameters": {
    "tags": ["cve", "misconfig"],
    "template_ids": ["reviewed-template-id"]
  },
  "source_media_type": "application/x-ndjson",
  "source_schema": "nuclei-jsonl",
  "normalization_state": "raw",
  "tool_revision": "<pinned-upstream-commit>",
  "tool_image_digest": "sha256:<immutable-image-digest>",
  "sensitivity": "internal",
  "retention_until": "2026-10-12T12:00:00Z",
  "artifacts": [
    {
      "kind": "tool_stdout",
      "uri": "s3://restricted-bucket/path/result.jsonl",
      "content_type": "application/x-ndjson",
      "size_bytes": 4096,
      "original_size_bytes": 4096,
      "sha256": "<64-lowercase-hex-digits>",
      "truncated": false,
      "sensitivity": "internal",
      "created_at": "2026-07-14T12:00:00Z"
    }
  ],
  "provenance": {
    "worker": "NucleiScanWorker",
    "network_contract": "http_proxy",
    "network_path": "http_proxy",
    "transport_transforms": ["jsonl_decode"]
  },
  "content_hash": "<64-lowercase-hex-digits>"
}
```

Значения в примере иллюстративны; source-native keys намеренно не
переименованы в ontology vocabulary.

## Идентичность и хеширование

Версия 1 вычисляет `content_hash` по детерминированной сериализации:

- `parser_type`;
- `source_url`;
- `raw_data`;
- `acquisition_parameters`;
- `source_media_type`;
- `source_schema`;
- `tool_revision`;
- `kind`, `content_type`, сохранённого/исходного размера, `sha256` и состояния
  усечения каждого артефакта; артефакты канонически сортируются, поэтому порядок
  списка не меняет identity.

По умолчанию `observation_id` равен `sha256:<content_hash>`. Изменчивые execution
fields вроде `task_id`, `observed_at`, correlation и provenance намеренно не
входят в content identity. Tenant/project/campaign и `authorization_scope` тоже
исключены, потому что это access context, а не содержимое источника.

Следствия:

- повторное execution может воспроизвести ту же observation identity;
- изменение tool revision или source-native payload создаёт другую identity;
- content identity не предоставляет доступ и не является tenant partition key;
- consumer ОБЯЗАН объединять `tenant_id` со своим authorization context;
- явно переданные identities проверяются по алгоритму version 1; несовпадения
  отклоняются.

`ScrapedRecord.content_hash` устаревшего контракта покрывает только его `data` и
не является `RawDocument.content_hash` ontology. Эти hashes ЗАПРЕЩЕНО подменять
друг другом.

## Инварианты `raw_data`

`raw_data` — структурно декодированный материал источника. Producers ОБЯЗАНЫ:

- сохранять source-native имена и значения полей;
- записывать каждую transport-only операцию в
  `provenance.transport_transforms`;
- сохранять raw bytes как артефакт до lossy decode, когда требуется точное
  доказательство;
- ограничивать output и переносить большие payloads в артефакты;
- хранить counts/manifests как acquisition metadata, а не inferred facts;
- никогда не добавлять canonical entity IDs, identity keys, normalized fields,
  merged records, semantic confidence или inferred relations;
- никогда не включать credentials или responses поставщика credentials.

`acquisition_parameters` сохраняет scope отрицательного доказательства: пустой
результат Nuclei для одного reviewed template set не должен молча считаться тем
же наблюдением, что пустой запуск с другим set. Адаптеры копируют только
объявленные payload keys. Proxy endpoints, headers, credentials, session
references и произвольные проигнорированные task fields исключаются; defaults
задаются закреплёнными tool revision и source schema.

Разбор JSONL в список, декодирование строк CSV, удаление оформления ANSI из
терминального вывода или деление нативного потока на исходные записи —
структурные операции. Приведение домена к нижнему регистру, канонизация URL,
слияние наблюдений host, перевод severity или сведение двух usernames к одному
человеку — семантика, поэтому здесь такая поебота ЗАПРЕЩЕНА. Канонизация
domain/IP/CIDR только для авторизации и безопасного вызова инструмента —
преобразование исполнения, а не нормализация сущностей. Она не должна
переписывать нативные записи инструмента; запрошенный scope запроса остаётся в
`acquisition_parameters`, а фактическая цель, отражённая в `raw_data`, является
только контекстом получения данных.

## Ссылки на артефакты

Каждый `ArtifactRef` содержит:

| Поле | Значение |
| --- | --- |
| `kind` | Стабильная роль артефакта: например raw stdout, screenshot или report. |
| `uri` | Durable local/S3-compatible locator. |
| `content_type` | Media type сохранённых bytes. |
| `size_bytes` | Число фактически сохранённых bytes. |
| `original_size_bytes` | Обязательный размер до усечения; для полного артефакта равен сохранённому размеру. |
| `sha256` | SHA-256 фактически сохранённых bytes. |
| `truncated` | Указывает, является ли сохранённый артефакт неполным. |
| `sensitivity` | `internal` или `restricted`. |
| `created_at` | Timestamp создания артефакта. |

Успешный output heavy tool завершается ошибкой, если превышает настроенный
artifact bound; молчаливое усечение запрещено. Failure diagnostics можно
усекать, но тогда ОБЯЗАТЕЛЬНО установить `truncated=true` и сохранить
`original_size_bytes`.

Consumers ОБЯЗАНЫ проверить требуемый `sha256` после получения и до parsing.
`uri` — locator, а не доказательство целостности. Неизвестные contract versions
и legacy artifact references без hashes отклоняются или помещаются в quarantine
до ontology projection.

Артефакты наследуют tenant access policy независимо от того, совпадает ли у
двух конвертов content ID. Outputs с credentials, персональными данными или
данными private repository требуют sensitivity `restricted` и соответствующего
зашифрованного storage.

## Provenance и оставшийся разрыв безопасности

Обычный provenance содержит worker class, tool binary, network contract/path,
наличие proxy, exit code, byte counts и список transport transforms. Provenance
не вправе перекрывать top-level поля tenant, authorization, sensitivity,
retention, identity или acquisition; такие записи не проходят validation.

`authorization_scope` — типизированный необратимый guard token, который
заполняется после worker target allow-list check. Его всё ещё недостаточно для
финальной security boundary. Перед включением mapping доверенное authorization
decision ОБЯЗАНО определить:

- identifier authorization subject/scope;
- acquisition policy version и decision ID;
- mapping downstream security labels;
- license/use restrictions, если применимо.

Операторский control plane уже реализует `OperatorApprovalRequest` и
подписанный HMAC-SHA256 одноразовый `ApprovalLease`. Lease связывается с
`tenant_id`, `task_id`, `task_digest`, `target_scope` и `capability`, имеет TTL,
`max_uses=1`, может быть отозван и проверяется worker перед исполнением. Эта
операционная авторизация resume не изменяет смысл `authorization_scope` и не
становится частью `RawObservationEnvelope`: projector всё равно требует
независимо доверенное downstream authorization decision.

`ApprovalLease` не содержит секретов. `SecretRef`, secret broker, передача
cookie, CAPTCHA answers, MFA codes и credential leases пока только
запланированы. До их реализации producers ОБЯЗАНЫ отклонять такие значения в
task payload и никогда не переносить их в `raw_data` или `provenance`.

Consumers ОБЯЗАНЫ fail closed, если обязательный authorization provenance
отсутствует. Им ЗАПРЕЩЕНО трактовать `sensitivity="internal"` как разрешение
публиковать ontology fact с public label.

`tool_image_digest` копируется из переданного оператором `TOOL_IMAGE_DIGEST`,
если он доступен. `retention_until` всё ещё требует внешней retention policy.
Consumers, которым нужна любая из этих гарантий, ОБЯЗАНЫ отклонить или
карантинировать null, а не выдумывать значение.

## Представление в Redis Streams

Успешная публикация в Streams создаёт одну запись с обоими контрактами:

```text
payload      = <legacy ScrapedRecord JSON>
observation  = <RawObservationEnvelope JSON>
```

Один `XADD` не даёт legacy result и его raw envelope разойтись. Поле намеренно
не называется `data`.

Ontology consumer ожидает либо строгий JSON `RawDocument` в `data`, либо плоские
поля `RawDocument`. Публиковать этот конверт как `data` небезопасно, потому что
только reviewed mapping и trusted policy decision вправе назначить
`entity_type` и создать его `RawSourceContext`.

Режим Lists публикует только legacy payload и не поддерживается как downstream
handoff.

## Проекция в онтологию

Downstream projector читает `observation`, проверяет конверт и артефакты и пишет
отдельный ontology stream. Он не импортирует и не изменяет код parser workers.

Projection требует явного версионированного mapping со следующими элементами:

- поддерживаемые `parser_type`, `source_schema` и `tool_revision`;
- версионированный route `source_system_id` для каждой parser/source family;
  проверенный downstream pipeline задаёт это значение для каждого pipeline
  instance;
- destination ontology `entity_type` и schema version;
- стратегия стабильного source-record ID;
- mapping tenant/authorization в downstream security label;
- retention и license decision;
- policy получения артефактов и проверки hashes.

Только после этих проверок projector вправе записать ontology stream field
`data`. `RawDocument` вычисляет собственную content identity из нативной записи
и стабильного mapping/tenant context; acquisition hash сохраняется отдельно как
`observation_content_hash`.

Unsupported versions, неизвестные entity mappings, отсутствующий authorization
context, непроверяемые артефакты, failures policy для restricted data и
retention conflicts отправляются в quarantine/DLQ проектора. Best-effort или
default-public projection ЗАПРЕЩЕНЫ.

## Правила совместимости

- Дополнительные optional fields могут оставаться в schema version 1 только
  тогда, когда старые consumers способны безопасно проигнорировать или
  отклонить их по явной upgrade policy.
- Изменение hash inputs, смысла поля, sensitivity semantics или required fields
  требует новой schema version.
- Consumers ОБЯЗАНЫ объявлять поддерживаемые versions и отклонять неизвестные.
- Source schemas и tool revisions являются provenance, а не versions конверта.
- Parser adapters не должны зависеть от downstream ontology schema packages.
- Downstream projectors не должны запускать scanners или обращаться обратно к
  временным directories workers.

Полное разделение ответственности, решение по IVRE и quarantine policy для
meta-tools описаны в `docs/ARCHITECTURE_BOUNDARIES.md`.

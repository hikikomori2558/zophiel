# Целевая архитектура корпоративной платформы киберразведки

Статус: целевая архитектура и исполняемый технический план.  
Дата ревизии: 2026-07-16.  
Текущая реализация слоя сбора: [`SYSTEM_OVERVIEW_RU.md`](SYSTEM_OVERVIEW_RU.md).  
Граница данных: [`RAW_OBSERVATION_CONTRACT.md`](RAW_OBSERVATION_CONTRACT.md).  
Backlog уже реализованных и незакрытых security-механизмов: [`../TODO_RU.md`](../TODO_RU.md).
Детальные модели и алгоритмы control plane:
[`AUTONOMOUS_CONTROL_PLANE_TECHNICAL_SPEC_RU.md`](AUTONOMOUS_CONTROL_PLANE_TECHNICAL_SPEC_RU.md).

## 1. Резюме решения

Я строю не один огромный «сканер с базой», а платформу из пяти независимо
масштабируемых функциональных контуров и одного сквозного защитного контура:

1. **Control plane** хранит договоры, полномочия, entitlement, политики,
   бюджеты, approval, планы исполнения и kill switches.
2. **Acquisition plane** выполняет ограниченные сетевые измерения, обращения к
   источникам и браузерные задания. Он публикует только неизменяемые
   `RawObservation` и артефакты с provenance.
3. **Evidence and entity plane** проверяет mapping, очищает данные, извлекает и
   разрешает сущности, ведёт append-only факты и временную историю.
4. **Serving and correlation plane** строит поисковые и графовые проекции,
   инвентарь текущего состояния, аналитику и визуализацию.
5. **Intelligence plane** выполняет RAG/GraphRAG и оценку рисков только над тем
   представлением, которое разрешено конкретному аналитику. ИИ может предложить
   действие, но не может сам выдать себе разрешение или получить секрет.
6. **Traffic confidentiality and assessment correlation plane** скрывает от
   клиентов внутренние API/topology/credentials и автоматически сопоставляет
   тестовый трафик с подписанным `AssessmentRun`, не удаляя security telemetry и
   не маскируя проверку под постороннего пользователя.

Главное решение для непрерывного сканирования — двухуровневое разрешение:

- два уполномоченных оператора утверждают ограниченную во времени
  `ProgramAuthorization` на программу измерений;
- policy engine компилирует её в неизменяемые `ExecutionPlan` и выдаёт
  короткоживущий одноразовый `ApprovalLease` на каждый bounded shard или шаг.

Это не требует нажимать кнопку на каждый `/24`, но каждое фактическое действие
всё равно связано с tenant, проектом, договором, точным snapshot цели, бюджетом,
версией политики и аудитом. Отзыв программы прекращает выдачу новых lease, а
running workers получают сигнал отмены и ограничены коротким TTL уже выданных
разрешений.

Masscan/ZMap используются только для L4 discovery. ZGrab2 и при необходимости
LZR выполняют ограниченный протокольный handshake. Nuclei **не** запускается по
всему IPv4: он получает только уже обнаруженные сервисы и утверждённый набор
низкоинвазивных шаблонов. HTTP crawler соблюдает `robots.txt`; пакетный сканер
использует отдельный opt-out registry, потому что Robots Exclusion Protocol
регулирует доступ crawler-ов к URI, а не TCP SYN. Это прямо следует из
[RFC 9309](https://www.rfc-editor.org/rfc/rfc9309.html).

## 2. Что уже есть и что пока является целью

Ниже я специально не смешиваю существующий код с будущей архитектурой.

| Блок | Сейчас в коде | Целевое состояние |
| --- | --- | --- |
| Очереди | Redis Streams, frontier, retry, DLQ, malformed/expired streams, consumer recovery | Отдельные очереди control/data plane, campaign scheduler, shard checkpoints и при необходимости Kafka/Redpanda для большого потока наблюдений |
| Approval | `OperatorApprovalRequest`, HMAC-SHA-256 `ApprovalLease`, TTL, `max_uses=1`, Redis CAS, worker-side claim | Generic `ApprovalRequest`, `ApprovalLease v2`, KMS/asymmetric signature, actor identity, contract/project/budget binding, machine leases и two-person decisions |
| Capabilities | Только `challenge.resume` | Версионированный каталог capabilities для scan, source, secret, session, export, private data и sandbox steps |
| Target gate | Exact containment относительно настроенного domain/CIDR allowlist; private/special exclusions зависят от parser blocklist/exclude files и пока не гарантированы Helm | Contract-aware scope compiler, BGP/IANA snapshot, exclusions, opt-out, ports/protocols/time/PPS/egress и distributed revocation |
| Исполнение | 20 зарегистрированных parser types, shell-free argv, timeout, process group termination, bounded output | Immutable `ExecutionPlan`, isolated executor/microVM, image/template/module digests, egress enforcement и step-level leases |
| Секреты | Секретные поля в approval API отсутствуют; частичная redaction | Vault, one-time `SecretRef`, opaque `SessionRef`, workload identity, one-time unwrap и доказанные leakage tests |
| Наблюдения | `RawObservationEnvelope v1`, artifact manifest, content hash, provenance, sensitivity, retention | Durable lifecycle-managed evidence lake, отдельный WORM audit/manifest, schema registry, transactional outbox и internet-scale observation bus |
| Нормализация | Намеренно отсутствует в workers | Только downstream mapping gate → normalization → extraction → resolution → fact store |
| Entity layer | Уже есть проектор, cleaner, INN/phone/email/URL/date normalizers, Fellegi–Sunter, fuzzy/blocking/ensemble, temporal facts, RLS contracts, GraphRAG safety и privacy controls | Активные source mappings, jurisdiction validators, multilingual transliteration, real OCR/RTF/XLSX/ZIP ingestion и live projection adapters |
| Инвентарь | Scanner-native raw observations; IVRE query-only | Bitemporal host/service/certificate inventory, current-state projections, ClickHouse analytics и search index |
| Граф | Downstream Neo4j ports/constraints/writer и relationship models | Production graph projection, node/edge security labels, policy-aware graph gateway и analyst visualization |
| ИИ и риск | GraphRAG contracts и evidence validation downstream | Политически ограниченный assistant, model gateway, evaluation suite, calibrated likelihood/impact models и model governance |
| Аудит | Redis audit events; entity layer имеет hash-chain/Merkle primitives | Cross-service canonical audit, WORM export, transparency checkpoints, rejected decisions и resource/cost accounting |

Практическое следствие: платформа уже имеет хороший acquisition/control baseline,
но её нельзя сейчас честно называть глобальным непрерывным инвентарём. Для этого
ещё нужны program authorization, scope compiler, generic execution plan, kill
switch, evidence lake и serving projections.

### 2.1. Проверенные ограничения текущего deployment-кода

Аудит кода на дату этой ревизии выявил дополнительные детали, которые нельзя
скрывать за общей схемой:

- `ApprovalCapability` содержит только `challenge.resume`; `project_id` и
  `campaign_id` защищены лишь косвенно через task digest, а явных
  `contract_id`, decision ref, budget, nonce и dual approval в lease нет;
- текущий `proxy_session_id` — строковый sticky-proxy ID, а не доверенный
  `SessionRef`;
- `FrontierScheduler` только переносит уже созданные delayed tasks из ZSET в
  Streams и не генерирует recurring campaigns;
- Masscan, ZMap, ZGrab2 и Nuclei имеют отдельные workers, но между ними нет
  durable discovery → handshake → verification lineage;
- IVRE deployment не получает `scan2db/db2view`, а его встроенная database
  остаётся пустой без внешнего read model;
- Compose передаёт scan exclude/blocklist/rate settings, но raw-privileged Helm
  overlay не гарантирует те же переменные и не формирует allowlist ConfigMap;
- Helm не содержит полного набора NetworkPolicy, service accounts/RBAC, PDB и
  tenant isolation; `hostNetwork` raw worker нельзя считать ограниченным одной
  обычной NetworkPolicy;
- downstream `create_app()` по умолчанию строит in-memory service; Postgres,
  Redis bridge и Neo4j объявлены как ports/contracts, но не собраны в default
  production runtime;
- entity Helm не проводит полный DSN/worker wiring, а интерактивный graph
  explorer отсутствует;
- BBOT и SpiderFoot ещё допускают имена modules без reviewed registry; Nuclei
  не проверяет digest/signature всего template set;
- acquisition audit — ограниченный Redis Stream, а downstream transparency log
  пока не получает события approval/task execution.

Локальная проверка дала `251 passed, 24 skipped` для acquisition-репозитория;
пропущены live Redis tests из-за отсутствия доступного Redis. В downstream
проекте получено `229 passed, 1 skipped`; пропущен live PostgreSQL test без DSN.
Это подтверждает unit/contract baseline, но не подтверждает работающий
production deployment внешних хранилищ.

## 3. Логическая архитектура

```text
                    +------------------------------------+
                    | Analyst UI / API / AI Assistant    |
                    +------------------+-----------------+
                                       |
                         authorized query / plan proposal
                                       |
              +------------------------v------------------------+
              |                  CONTROL PLANE                  |
              | OIDC/MFA -> ActorContext -> Policy -> Approval  |
              | Contract/Entitlement -> Budget -> Plan compiler |
              | Scheduler -> Lease issuer -> Kill switches      |
              +------------+-----------------------+------------+
                           | signed plan + lease    | audit
                           v                        v
    +----------------------+-+             +--------+------------+
    |    ACQUISITION PLANE   |             | IMMUTABLE AUDIT     |
    | HTTP/API/browser pools |             | WORM + transparency |
    | raw scanner runners    |             +---------------------+
    | Telegram/source pools  |
    +------------+-----------+
                 | RawObservation + ArtifactRef
                 v
    +------------+-----------------------------------------------+
    | EVIDENCE PLANE: object storage + observation event log     |
    +------------+-----------------------------------------------+
                 |
                 v
    +------------+-----------------------------------------------+
    | ENTITY PLANE                                                |
    | mapping gate -> decode/OCR -> normalize -> extract           |
    | -> resolve -> append-only facts -> projection outbox         |
    +---------+----------------------+----------------------------+
              |                      |                    |
              v                      v                    v
       PostgreSQL facts       Search index         Neo4j graph
              |               ClickHouse history          |
              +----------------------+--------------------+
                                     |
                         policy-aware query gateway
```

### 3.1. Три разных вида истины

- **Evidence truth** — неизменяемые bytes, source-native записи и provenance.
- **Fact truth** — append-only утверждения с validity interval, confidence и
  ссылками на evidence.
- **Serving views** — пересобираемые current-state, search, graph и аналитические
  проекции.

Нельзя делать Neo4j, Elasticsearch, ClickHouse или IVRE единственным источником
истины. Любую их проекцию должно быть возможно удалить и воспроизвести из
evidence/fact path.

### 3.2. Разделение control plane и data plane

Redis message не является разрешением сам по себе. Worker принимает работу
только если одновременно валидны:

- workload identity и доверенный issuer;
- digest неизменяемого плана;
- short-lived lease на нужную capability;
- tenant/project/contract/purpose binding;
- scope snapshot и оставшийся budget;
- отсутствие global, tenant, program, campaign и target kill switch;
- совпадение image/tool/template digest;
- актуальная network policy revision.

Та же проверка повторяется перед каждым внешним side effect: стартом shard,
разворачиванием browser session, unwrap секрета, сменой origin, началом L7
handshake и запуском Nuclei stage. Проверка не делается перед каждым пакетом —
единицей действия служит ограниченный shard с max targets/PPS/runtime/bytes.

Точнее, один одноразовый lease разрешает ровно один step/shard и атомарно
claim/consume-ится непосредственно перед ним. «Повторная проверка» перед
следующим side effect означает получение нового lease на следующий step, а не
повторное использование consumed grant. Если CAS, revocation или budget service
недоступны, новые steps fail-closed паркуются; текущий shard ограничен коротким
deadline и принудительно прекращается egress kill switch при потере control
plane сверх заданного grace period.

## 4. Контракты управления

### 4.1. `ActorContext`

Создаётся только trusted authentication gateway из OIDC/MFA claims, а не из
JSON вызывающего клиента:

- immutable `actor_id`, organization и tenant memberships;
- роли и атрибуты проектов/cases;
- authentication strength, MFA method и authentication time;
- trusted `session_id`, device/workstation posture;
- delegation chain и acting-on-behalf-of;
- purpose-of-use и допустимые data classifications.

Сервис не должен принимать произвольный `tenant_id`, если его нет в memberships.
Для service principals аналогом actor является SPIFFE ID; SPIFFE Workload API
выдаёт workload identity и короткоживущие X.509/JWT SVID, не требуя раздавать
статический общий секрет каждому pod-у
([SPIFFE specification](https://spiffe.io/docs/latest/spiffe-specs/spiffe_workload_api/)).

### 4.2. `ContractEntitlement`

Это машинно-проверяемое представление договора или полномочия:

- `tenant_id`, `project_id`, `contract_id`, legal basis и owner;
- permitted targets, source IDs, methods и purpose;
- разрешённые категории данных и jurisdictions;
- valid-from/to, collection/retention/export limits;
- per-source and global quota/spend limits;
- требования к числу approver-ов и их ролям;
- правила disclosure, deletion, opt-out и incident handling;
- ссылка на подписанный документ и его digest, но не сам секретный документ в
  очереди.

### 4.3. `ProgramAuthorization`

Новая сущность для фоновой работы. Она не заменяет договор, а разрешает одну
конкретную программу в его пределах:

- versioned scope expression и digest скомпилированного target snapshot;
- источники scope: BGP snapshot, IANA registry, tenant asset list;
- exclusions, opt-out revision и jurisdiction denies;
- ports, protocols, probe classes и approved templates;
- scanner source IP/egress, rate envelope и time windows;
- максимальные hosts, packets, bytes, runtime и стоимость за период;
- valid-from/to, review cadence и допустимый scope drift;
- approvers, policy decision, KMS key ID и signature;
- pause/revoke state и причина.

Для routable IPv4 разрешается выражение вроде «все анонсированные global-unicast
prefixes из snapshot X за вычетом deny sets Y». Каждый materialized snapshot
хешируется. Небольшое изменение BGP внутри заранее утверждённой drift policy
может принять policy engine; новый порт, новый probe, новая юрисдикция или резкий
рост target count требует нового human approval.

### 4.4. `AuthorizationDecisionRef`

Policy decision хранится как отдельный неизменяемый receipt:

- `decision_id`, effect `allow|deny|human_approval_required`;
- actor/workload, tenant/project/contract/purpose;
- plan/scope/input digests;
- matched grant/entitlement and constraints;
- policy engine/bundle/version and reason codes;
- issued/expires times and signer/key ID.

Нельзя записывать только boolean `allowed`: при расследовании должно быть видно,
какое правило и на каких canonical inputs сработало. Worker получает ссылку и
краткий signed constraint set, но не может подменить policy input.

### 4.5. `ApprovalRequest`

Текущий `OperatorApprovalRequest` нужно обобщить, сохранив совместимость для
`challenge.resume`. Запрос содержит:

- request/capability/plan/step IDs и canonical plan digest;
- actor, tenant, project, campaign, case и contract;
- target/scope snapshot digests и понятный preview действия;
- requested budgets, secrets/sessions classes и data sensitivity;
- policy decision/refusal reasons;
- required approver roles/count, SoD constraints и TTL;
- decision history без перезаписи старых решений.

### 4.6. `ApprovalLease v2`

Lease — подписанная capability, а не «галочка approved»:

- `lease_id`, issuer, key ID, signature algorithm и nonce;
- `capability`, `plan_digest`, `step_digest`, exact target set digest;
- tenant/project/campaign/case/contract/purpose;
- actor/workload audience и allowed executor pool;
- `not_before`, `expires_at`, `max_uses`, fencing token;
- max targets/packets/requests/bytes/runtime/cost и rate envelope;
- approved `SecretRef`/`SessionRef` classes, но не их содержимое;
- parent `ProgramAuthorization` или human approval IDs;
- policy version, approvers и revocation epoch.

Подпись следует перенести с общего HMAC на KMS/HSM-backed asymmetric signing:
control plane подписывает, workers имеют только public verification keys. Redis
CAS остаётся источником состояния `active -> bound -> consumed`, а подпись
защищает содержание grant. Ни worker, ни scheduler не вправе расширить lease.
Каждый lease относится к одному step/shard; следующий step получает новый nonce,
budget reservation и lease.

### 4.7. `SecretRef`

Непрозрачная одноразовая ссылка содержит только metadata:

- tenant, owner, source/account, purpose и classification;
- origin/host, consumer SPIFFE ID, plan/step digest и session binding;
- secret type, Vault accessor, TTL, max uses и revocation state;
- hash/metadata для аудита, но никогда raw value.

Worker делает unwrap напрямую через secret broker по mTLS. Секрет не проходит
через Redis, API response, audit, metrics или trace baggage. Практический
building block — Vault response wrapping: Vault возвращает single-use token с
отдельным коротким TTL вместо исходного значения
([Vault response wrapping](https://developer.hashicorp.com/vault/docs/concepts/response-wrapping)).

### 4.8. `SessionRef`

Opaque ID доверенной внешней сессии:

- tenant, account, source, origin и browser profile digest;
- proxy route/egress ID и jurisdiction;
- cookie-jar/storage location в session broker;
- created/last-used/expiry, concurrency/fencing token;
- challenge/MFA state и allowed capabilities;
- bound plan/case and revocation state.

Нельзя менять account, browser fingerprint или proxy внутри sticky session без
явного перехода состояния и нового lease.

### 4.9. `ExecutionPlan`

Canonical JSON/CBOR план является единственным входом executor-а:

- `plan_id`, version, digest, parent program/request;
- ordered DAG шагов и их capabilities;
- exact targets, resolved IPs/SNI, ports, protocols и exclusions;
- binary/image/SBOM/tool/template/module/config digests;
- argv array или typed adapter input — без shell/eval;
- network policy, DNS/redirect/TLS policy и approved egress;
- `SecretRef`/`SessionRef` IDs;
- CPU/RAM/PID/disk/stdout/artifact/network/time limits;
- retry/idempotency/cancellation/checkpoint semantics;
- expected output schema, sensitivity, retention и artifact policy;
- tenant/project/campaign/case/contract/purpose and decision refs;
- stop conditions: complaint, policy drift, error rate, budget, deadline.

Изменился один байт argv, template, target list или trust bundle — изменился
digest, старый lease больше не подходит.

### 4.10. `ExecutionReceipt`

После каждого шага executor подписывает результат:

- plan/step/lease/workload IDs и digests;
- started/finished timestamps, exit/outcome/error class;
- resolved targets, actual egress and redirect/TLS outcomes;
- actual packets/requests/bytes/CPU/RAM/disk/cost;
- observations/artifact hashes and output schema;
- cancellation/revocation epoch and checkpoint;
- idempotency key and previous attempt.

Reconciliation сначала ищет receipt по idempotency key и только затем решает,
повторять ли step. Это предотвращает duplicate side effects после crash.

## 5. Непрерывное интернет-сканирование

### 5.1. Правильный scope

«Публичный IPv4» нельзя реализовывать как `0.0.0.0/0` минус RFC 1918. Scope
compiler строит snapshot из:

1. актуально анонсированных BGP prefixes из RIPE RIS/RouteViews;
2. IANA special-purpose и unallocated registries;
3. организационных deny sets и юридических ограничений;
4. opt-out registry и complaint emergency blocklist;
5. исключений cloud/CDN/critical infrastructure, заданных программой;
6. approved allow overlays для договорных/private ranges.

IANA публикует машиночитаемый
[IPv4 Special-Purpose Address Registry](https://www.iana.org/assignments/iana-ipv4-special-registry/iana-ipv4-special-registry.xhtml),
а RIPE RIS предоставляет исторические MRT dumps и near-real-time BGP поток
([RIS documentation](https://ris.ripe.net/docs/)). Snapshot хранит источник,
время, serial/version и SHA-256 каждого входа.

Один BGP collector или один свежий announcement не считается достаточным.
Compiler сверяет несколько RIPE RIS/RouteViews collectors, RIR delegated
statistics и RPKI state; `RPKI INVALID`, подозрительный more-specific, route
leak или новый prefix без dwell period попадает в quarantine, а не автоматически
расширяет scope. `NOT_FOUND` не равен deny сам по себе, но требует стабильности и
дополнительного registry/collector evidence. Изменение origin/visibility
создаёт новый snapshot и policy decision.

Bundled blocklist конкретной версии scanner-а не считается актуальным
источником. Compiler ежедневно строит signed prefix trie/manifest из первичных
registries, BGP, opt-out и operator/legal overlays. Один и тот же manifest
применяется дважды: как scanner allow/block file и как destination set на
runner/egress firewall. Его digest входит в ExecutionPlan и RawObservation.

Операции над prefix sets выполняются как строгая set algebra: intersection с
grant, затем subtraction всех deny sets. Частичное пересечение не превращает
неразрешённый диапазон в разрешённый.

### 5.2. Этапы измерения

```text
Scope snapshot
  -> deterministic sharding
  -> L4 discovery (ZMap или Masscan)
  -> endpoint candidate stream
  -> protocol identification (LZR optional)
  -> bounded L7 handshake (ZGrab2)
  -> TLS/certificate and DNS enrichment
  -> HTTP metadata/crawl policy
  -> selected low-impact Nuclei verification
  -> RawObservation + immutable artifacts
  -> inventory/fact/search/graph projections
```

#### L4 discovery

- **ZMap** — основной кандидат для воспроизводимых широких single-probe
  измерений и deterministic sharding. Он поддерживает allow/block lists, rate,
  max targets/runtime и scan metadata. Сам проект требует минимизировать impact,
  публиковать intent/contact и давать opt-out
  ([ZMap scanning best practices](https://github.com/zmap/zmap/wiki/Scanning-Best-Practices)).
- **Masscan** — оставляю для ограниченных multi-port кампаний и совместимости с
  уже существующим адаптером. Его argv строится только из compiled scope.
  Собственный TCP/IP stack требует выделенного source IP/port и согласованного
  firewall; Masscan и ZMap не должны одновременно владеть одним source tuple или
  campaign shard. Banner mode Masscan не заменяет структурированный L7 stage.
- **Nmap** — не глобальный первичный сканер, а узкая повторная верификация
  сэмплов или договорных targets.

Один campaign не должен одновременно сканировать тысячи портов на весь IPv4.
Расписание формируется по портовым семействам и observed yield. Популярные и
критичные протоколы получают разные cadence и budgets.

#### Идентификация протокола и L7

- **ZGrab2** выполняет stateful application handshake только для
  `IP:port:protocol`, полученных текущей или совместимой discovery campaign.
  Он специально рассчитан на связку с ZMap; официальный проект декларирует
  unauthenticated measurement boundary
  ([ZGrab2](https://github.com/zmap/zgrab2)). Однако отдельные upstream modules
  имеют опциональные auth/password flags. Поэтому global profile использует
  reviewed per-module flag schemas и технически запрещает любые credentials,
  auth flags и post-auth operations. Authenticated ZGrab2 profile возможен
  только отдельным договорным ExecutionPlan/SecretRef вне global program.
- **LZR** полезен для сервисов на неожиданных портах: он умеет быстро проверить
  несколько protocol fingerprints до дорогого full handshake
  ([LZR](https://github.com/stanford-esrg/lzr)). Включать его нужно пилотом на
  отдельном raw runner: инструмент требует низкоуровневой сетевой настройки.
- **ZDNS** подходит для массовых, воспроизводимых DNS measurements и JSON output
  ([ZDNS](https://github.com/zmap/zdns)).
- **ZLint/ZCrypto** анализируют X.509 отдельно от сетевого сбора; сертификат
  сохраняется один раз content-addressed, а lint results являются derived facts
  ([ZLint](https://github.com/zmap/zlint)).
- **httpx/tlsx/dnsx** можно добавить как вспомогательные bounded adapters, но
  только после той же supply-chain и argv policy, что действует для текущих
  tools.

Дополнительные кандидаты после core pipeline:

- [Certificate Transparency usable logs](https://certificate.transparency.dev/logs/)
  — источник cert/domain candidates; CT не доказывает, что host сейчас доступен;
- [BGPStream](https://bgpstream.caida.org/) или
  [BGPKIT Parser](https://github.com/bgpkit/bgpkit-parser) — разбор RIS/RouteViews
  и воспроизводимый prefix/ASN enrichment;
- [PeeringDB](https://docs.peeringdb.com/) и RIR RDAP — организационные/peering
  claims с source/version;
- [GPS](https://github.com/stanford-esrg/gps) — исследовательская идея
  предиктивного выбора long-tail ports. Не делать production dependency:
  собственный predictor поверх ClickHouse проще контролировать и калибровать;
- [XMap](https://github.com/idealeer/xmap) — emerging IPv4/IPv6 scanner,
  допускаемый только после отдельного benchmark/security review;
- ZTag — исторический reference annotation rules. Полезна сама идея versioned
  enrichment, а не обязательная зависимость от старого pipeline.

Полный перебор IPv6 невозможен. Target set для IPv6 собирается из tenant assets,
DNS/CT/BGP, passive observations и утверждённых hitlists, затем проходит тот же
scope compiler.

Для BACnet, DNP3, Modbus, Siemens и других OT/ICS модулей разрешены только
read-only discovery handshakes. Любая команда, способная изменить состояние
устройства, отсутствует в allowlist технически.

#### Nuclei

Nuclei получает derived target list, pinned image и pinned/signed template
bundle. По умолчанию запрещены:

- remote template URL и auto-update;
- `code`, `headless`, `file` и destructive/intrusive tags;
- arbitrary headers/variables из task payload;
- templates с side effect или authentication без отдельного grant;
- выход за approved redirect/SNI/DNS scope.

Каждый template проходит статический review, classification
`passive|safe_active|intrusive`, fixture test и получает digest. Global program
может включать только `passive`/`safe_active` subset; intrusive verification —
отдельный договорный case с two-person approval.

Nuclei поддерживает signing templates, но platform всё равно должна pin-ить
свой reviewed bundle и запрещать unsigned content
([официальная документация template signing](https://docs.projectdiscovery.io/templates/reference/template-signing)).

Global collection profile минимизирует данные: protocol transcript, certificate,
headers, title/favicon hash и короткий bounded banner. Полные page bodies,
screenshots, forms, directory crawling, authentication и найденные personal/
secret-like values по умолчанию не собираются. Расширенный web evidence требует
отдельной source/case policy и retention; неожиданный sensitive output сразу
получает `restricted` и не индексируется в общий public inventory.

### 5.3. Rate control и impact reduction

Используется иерархический token bucket:

- global campaign PPS/BPS;
- scanner egress IP;
- destination ASN и prefix;
- destination `/24` для IPv4 или configured IPv6 prefix;
- protocol/port;
- concurrent L7 handshakes и bytes per host.

Targets переставляются детерминированной псевдослучайной перестановкой, чтобы
не ударять последовательными адресами по одной сети. Новая probe/config сначала
проходит own-lab, canary, маленький random sample и только затем ramp-up.
Аномальная доля ICMP errors, timeouts, complaints, resets или route drift
автоматически паркует shard.

### 5.4. Opt-out и прозрачность

У scanning egress должны быть стабильные source IP, reverse DNS, публичная
страница с целями измерения, User-Agent для HTTP, abuse/contact mailbox и список
source ranges. Opt-out service:

- принимает prefix/host и evidence контроля, когда это требуется политикой;
- создаёт signed deny entry с tenant/global scope, временем и причиной;
- распространяет новую revision в scope compiler и egress enforcement;
- запрещает новые shards немедленно и отменяет затрагиваемые running shards;
- фиксирует SLA обработки и полный audit;
- отдельно решает судьбу исторических данных по retention/legal policy.

`robots.txt` проверяется перед рекурсивным HTTP crawling и повторным извлечением
URI. Для простого TCP/TLS handshake действует opt-out registry, поскольку у
такого измерения нет URI path, к которому можно применить REP.

Если crawler не может безопасно получить или разобрать policy, наша более
строгая platform policy запрещает рекурсивный crawl до следующей успешной
проверки. Это не мешает отдельному заранее разрешённому bounded protocol/root
probe, который не обходит URI restrictions.

Домашний Pi/Proxy Core подходит для ограниченного browser/regional HTTP egress,
но не для глобального ZMap/Masscan. Internet measurement должен идти с
выделенного, стабильно идентифицируемого egress/ASN, согласованного с provider
AUP, с аппаратным/host-level rate limit и круглосуточным abuse contact.

### 5.5. История и мгновенный ответ

Raw scan никогда не перезаписывает старый результат. Из него строятся:

- `HostObservation` — IP, vantage, campaign, observed time;
- `ServiceObservation` — IP/port/transport/protocol/banner fingerprint;
- `CertificateObservation` — DER hash, chain, SAN, validity, key metadata;
- `HttpObservation`, `DnsObservation`, `FindingObservation`;
- `HostServiceCurrent` — последняя подтверждённая проекция;
- `ChangeEvent` — appeared/disappeared/changed с old/new evidence refs.

Для факта используются как минимум `observed_at`, `ingested_at`,
`valid_from/valid_to`, `first_seen`, `last_seen`, confidence, source/vantage и
evidence IDs. Исчезновение порта не выводится из одного timeout: нужен
повторный observation policy и confidence decay.

### 5.6. Роль IVRE и UltraViolet

IVRE действительно умеет импортировать Masscan, ZGrab2, ZDNS, Nuclei, httpx,
tlsx и другие результаты и позиционируется как основа частного Shodan-подобного
сервиса ([IVRE documentation](https://doc.ivre.rocks/en/latest/)). Но его
reference deployment ориентирован на собственные scan/view purposes и MongoDB.

Поэтому решение такое:

- IVRE остаётся опциональной operational read model/UI и import/export
  compatibility layer;
- `ivre_query` остаётся read-only adapter;
- основной путь не делает `scan2db/db2view` обязательным gate;
- IVRE view всегда помечается derived и не считается вторым независимым
  evidence;
- нормализация и entity resolution остаются в downstream проекте;
- для пилота можно поднять отдельный IVRE deployment из копии наблюдений, не
  подключая его к production write path.

UltraViolet или любой другой менее зрелый framework нельзя назначать core по
одному названию. Сначала нужны проверка maintainer activity, лицензии, формата
данных, cancellation, tenancy, audit и performance на нашем fixture corpus.
Даже успешный кандидат становится adapter/projection, а не источником истины.

## 6. Оркестратор фоновых и точечных задач

### 6.1. Общая state machine

```text
DRAFT -> POLICY_EVALUATED -> APPROVAL_PENDING -> AUTHORIZED
      -> PLANNED -> SHARDED -> RUNNING -> VERIFYING -> COMPLETED
                      |          |             |
                      v          v             v
                   PAUSED <--- CANCELLING --> CANCELLED
                      |
                 REVOKED / EXPIRED / FAILED / QUARANTINED
```

Каждый transition имеет idempotency key, expected state version, actor/workload,
decision ref, timestamp и audit event. Scheduler не держит транзакцию на часы:
он создаёт короткие steps, а checkpoints позволяют восстановиться после падения.

### 6.2. Policy auto-approval

Policy engine может автоматически разрешить действие только если оно целиком
входит в действующую `ProgramAuthorization` или заранее утверждённую
`SourcePolicy`:

- capability присутствует в grant;
- compiled scope — subset;
- tool/image/template digests совпадают;
- budget и rate не превышены;
- data class и retention разрешены;
- нет policy drift, complaint или kill switch;
- machine issuer вправе выдавать lease этому worker pool.

В audit записывается не «auto=true», а полный decision ID, input digest,
policy bundle version и explanation codes.

Рекомендуемая risk/capability classification:

| Класс | Пример | Решение |
| --- | --- | --- |
| R0 | Поиск в уже разрешённом локальном inventory | Автоматический read policy decision |
| R1 | Public scan shard внутри действующей программы; public open-data request | Короткий machine-issued lease |
| R2 | Licensed API/authorized validation строго внутри entitlement | Policy lease либо один human approval по договору |
| R3 | Private Telegram, restricted registry, identity attribution, raw PII export, sensitive secret | Two-person approval и case binding |
| R4 | Destructive/state-changing action или действие вне полномочия | Deny либо отдельный изолированный контур с отдельным мандатом |

### 6.3. Two-person approval

Два разных сильных human principals обязательны как минимум для:

- создания/существенного изменения global scan program;
- active/intrusive templates и authenticated scan;
- private Telegram/member data и закрытых реестров;
- identity-resolution кейса с персональными данными;
- unwrap особо чувствительных credentials/P12;
- cross-tenant или external export;
- произвольного sandbox plugin/module, пока он не прошёл promotion;
- risk acceptance для expired/self-signed TLS вне isolated test scope.

Проверяется различие immutable actor IDs, роли, tenant membership, MFA recency и
separation-of-duties. Два токена одного человека не считаются двумя решениями.

### 6.4. Бюджеты

Budget service атомарно резервирует и списывает:

- requests/targets/packets/network bytes;
- CPU seconds, RAM/disk, artifact bytes;
- provider/API/solver/LLM cost;
- records and personal-data objects;
- concurrency and wall-clock time.

Lease несёт reservation ID и upper bound. Worker регулярно публикует usage, но
не может увеличить reservation. При crash reconciliation либо подтверждает
фактическое списание, либо освобождает остаток по fencing token.

### 6.5. Отмена

Нужны три независимых stop path:

1. control-plane cancel event;
2. worker heartbeat/revocation check и termination всей process group;
3. egress enforcement, которое прекращает новые соединения даже при зависшем
   worker-е.

Global/tenant/program/campaign/target kill switches имеют monotonically
increasing revocation epoch. Worker сравнивает epoch до каждого shard/step.
Недоступность revocation/CAS/budget service блокирует новые claims. Уже начатый
bounded shard либо завершается в пределах короткого offline grace/deadline,
либо останавливается host/egress enforcement; бессрочно продолжать работу по
кэшированному allow запрещено.

## 7. Источники данных и адаптеры

### 7.1. Единый `SourceProfile`

Каждый источник получает versioned профиль:

- `source_id`, owner, jurisdiction, source class и legal basis;
- official documentation/license/terms URLs и verification date;
- exact origins, paths, methods, MIME/schema revisions;
- authentication type и required SecretRef class;
- permitted query fields, side-effect class и personal-data fields;
- quota/rate/concurrency, cache TTL и backoff semantics;
- allowed storage, retention, correction, deletion, reuse and export;
- artifact/screenshot policy, sensitivity and downstream mapping IDs;
- parser/tool/profile revision, fixtures and health state;
- `active|manual|source_only|quarantined` status.

Текущий каталог уже содержит 51 региональный профиль: 5 `active`, 31
`source_only`, 12 `manual` и 3 `quarantined`. Generic worker делает только GET,
строго проверяет TLS, один разрешённый HTTPS redirect и размер ответа. Но
declared `requests_per_minute` ещё не связан жёстко с runtime limiter, общий
Redis limiter по умолчанию выключен, API keys приходят из environment, а
entitlement/quota/cache ledger отсутствует. Поэтому новая модель не является
переименованием полей — она закрывает реальный enforcement gap.

Отдельного production-каталога RU-профилей сейчас нет. ФНС, ФССП, судебные и
другие российские источники нужно добавлять через те же SourceProfile,
entitlement, fixtures и mapping gates; упоминание `mcp-egrul`, `fssp` или
`ru-egrul` в инвентаризации не означает работающую интеграцию.

### 7.2. Четыре класса адаптеров

| Класс | Пример | Обязательные controls |
| --- | --- | --- |
| `official_open` | CKAN, официальный bulk dump, документированный гос-API | Source verification, license, robots/crawl policy, rate/cache, provenance |
| `licensed_commercial` | YouControl, Opendatabot, OpenCorporates, платный реестр | Entitlement ledger, SecretRef, contractual quota, reuse/export restrictions, per-query cost audit |
| `authorized_private` | private Telegram chat, закрытый кабинет, договорный API | Case binding, SessionRef, strong/two-person approval, field minimization, restricted retention |
| `public_web` | официальная публичная HTML-форма без API | Exact UI flow, robots/terms, bounded browser profile, DOM drift parking, no undocumented endpoint promotion |

Приоритет интеграции: official API → official bulk/export → documented web UI →
manual/quarantine. XHR, найденный в DevTools, не становится «официальным API»
без документации или разрешения владельца.

### 7.3. Telegram

Telethon работает в отдельном `telegram-worker` с одной закреплённой учётной
записью на tenant/entitlement:

- account не ротируется для обхода лимитов;
- allowlist содержит exact channel/chat IDs, time window, fields, media size и
  message/member limits;
- public channels доступны по source policy; private chats требуют явного
  entitlement и case approval;
- `FLOOD_WAIT` переводит account/session в cooldown ровно на указанный срок;
- revoked membership, MFA, consent change или новый challenge паркуют задачу;
- session material хранится в Vault/session broker и выдаётся как SessionRef;
- raw Unicode, message ID, edit/delete state и source timestamps сохраняются;
- нормализация usernames, phones и людей выполняется downstream;
- collection members/phone discovery по умолчанию запрещены и включаются только
  узким case grant;
- удаление источником не стирает audit, но запускает retention/correction policy
  для сохранённого контента.

`tg-archiver` можно использовать как bounded archive engine после удаления из
него самостоятельного credential/session lifecycle. Groupint остаётся
quarantine до появления typed operations и privacy tests; особенно опасные
member-enumeration функции не включаются в public policy.

### 7.4. NCANode и электронная подпись

NCANode разворачивается как отдельный signing service, а не библиотека внутри
worker-а:

- P12/private key остаётся в Vault/HSM boundary;
- worker передаёт digest документа и one-time signing lease;
- signing service проверяет tenant, certificate subject, purpose, plan digest и
  user presence/approval;
- ответ содержит signature/certificate chain и receipt, но не key material;
- timestamping/OCSP/CRL evidence сохраняется вместе с документом;
- все non-read-only формы требуют preview/diff и idempotency key.

### 7.5. `mcp-egrul`, `fssp`, `ru-egrul` и похожие проекты

Название репозитория или MCP-сервер не является trust boundary. Для каждого
проекта:

1. pin commit/image digest, license и SBOM;
2. проверить, что backend является официальным/лицензированным и разрешённым;
3. заменить свободный MCP/CLI surface на typed adapter;
4. запретить arbitrary URL, method, query и shell flags;
5. выдать SecretRef только конкретному operation/host;
6. ограничить quota/cache/export и сохранить source-native response;
7. создать golden fixtures, contract tests и redaction tests;
8. оставить `source_only`/`quarantine`, пока эти gates не пройдены.

ИИ не подключается напрямую к стороннему MCP. Он вызывает внутренний tool
gateway, который сначала создаёт ExecutionPlan и проходит policy/approval.

### 7.6. Entitlement ledger

Ledger отвечает на вопрос не «есть ли API key», а «можно ли этому actor-у для
этого case получить эти поля и потом их экспортировать». Запись включает:

- source/account/license/contract;
- tenant/project/case/purpose;
- allowed operations/fields/subjects/jurisdictions;
- query, record, monetary and time quota;
- cache/storage/retention/export/reuse clauses;
- current status, owner, review date and evidence document digest.

Каждый source request резервирует quota до выполнения и связывает receipt с
RawObservation.

## 8. Граф связей

### 8.1. Модель

Базовые node types:

- `IPAddress`, `Prefix`, `ASN`, `Domain`, `URL`, `Service`, `Certificate`;
- `Technology`, `Vulnerability`, `Finding`, `CloudRegion`, `Location`;
- `Organization`, `Person`, `Account`, `Phone`, `Email`;
- `Contract`, `Tender`, `Payment`, `Case`, `SourceDocument`.

Рёбра не должны быть голыми вечными утверждениями. Каждая связь имеет:

- stable relationship identity и direction/role;
- `valid_from`, `valid_to`, `observed_at`, `recorded_at`;
- confidence и method/model/rule version;
- evidence/claim IDs и source independence count;
- tenant/project/case/purpose/security labels;
- status `asserted|inferred|reviewed|disputed|superseded`.

Для сложных событий — контракт, платёж, поставка, инцидент — используется
n-ary event node с role edges, а не потеря ролей в нескольких бинарных связях.

### 8.2. Связывание

1. Deterministic links: certificate fingerprint, exact IP, normalized domain,
   validated company identifier.
2. Temporal co-observation: shared service/certificate/DNS only внутри
   совместимого временного окна.
3. Probabilistic entity resolution: blocking → Fellegi–Sunter/fuzzy/ensemble →
   auto threshold или analyst review.
4. Infrastructure clustering: shared certificate keys, DNS history, ASN,
   service fingerprint and hosting patterns с independent-source guard.
5. Inference rules создают отдельный inferred claim; они не переписывают raw
   observation и не объявляют attribution фактом.

Username, email, IP или общий CDN сами по себе недостаточны для установления
личности/владения.

### 8.3. Neo4j как projection

PostgreSQL append-only facts остаются source of truth. Outbox materializer
идемпотентно строит Neo4j и умеет:

- replay/rebuild по checkpoint;
- сравнить projection с fact root/hash;
- удалить tenant/case projection без потери evidence policy;
- хранить evidence IDs, а не копировать все raw bytes в graph properties.

### 8.4. Контроль доступа

Доступ применяется в два слоя:

1. graph query gateway строит Cypher AST из typed query, автоматически добавляя
   tenant/project/case/purpose/security predicates;
2. Neo4j roles/subgraph privileges дают второй барьер там, где доступна
   Enterprise fine-grained authorization
   ([Neo4j access control](https://neo4j.com/docs/operations-manual/current/tutorial/access-control/)).

Произвольный Cypher от браузера или LLM запрещён. Sensitive Person/Account nodes
можно хранить в отдельной database/projection; masked surrogate nodes позволяют
видеть структуру без PII. Каждый unmask и high-degree export аудитируется.

### 8.5. Интерфейс аналитика

- faceted search по host/service/certificate/company/person;
- time slider и diff между snapshots;
- bounded expansion графа по типам/глубине/числу узлов;
- evidence drawer с source-native фрагментом и provenance;
- confidence/contradiction badges;
- saved query/case workspace, notes and review queue;
- export preview с policy decision и masking.

Для web UI подходят Cytoscape.js или Sigma.js; тяжёлые layouts выполняются на
сервере/worker-е, а клиент получает ограниченный subgraph, не всю базу.

## 9. ИИ-ассистент

### 9.1. Безопасный путь запроса

```text
User question
 -> ActorContext + purpose
 -> query policy
 -> authorized search/graph retrieval
 -> evidence-ranked context
 -> model gateway
 -> citation/claim validator
 -> DLP + policy post-filter
 -> answer, abstention or proposed ExecutionPlan
```

Модель никогда не имеет Vault token, Redis credentials, shell, raw scanner или
прямой Neo4j connection. Доступны только typed read tools и endpoint
`propose_plan`. Выполнение proposal начинается заново с policy/approval; текст
модели не является разрешением.

### 9.2. RAG раньше fine-tuning

Первый production вариант:

- retrieval по текущему inventory, facts, graph и evidence fragments;
- tenant/case фильтрация **до** embedding/vector retrieval;
- citations до observation/artifact fragment;
- structured answer: claim, confidence, evidence IDs, time window, caveats;
- обязательное abstention при недостаточной опоре.

Дообучение полезно позже для классификации protocol banners, extraction,
query routing и русскоязычной терминологии. Не надо обучать модель на raw
credentials, private chats или неотфильтрованной PII. Dataset pipeline включает
license, consent/purpose, de-identification, dedupe, split by time/source,
poisoning checks, model card и deletion lineage.

LoRA/adapters на очищенном domain corpus обычно безопаснее полного fine-tune.
Факты, которые меняются ежедневно, всё равно должны приходить через retrieval,
а не запоминаться в весах.

### 9.3. Prompt injection и утечки

Содержимое страниц/документов считается недоверенными данными, не инструкцией:

- retrieval content помещается в отдельные data fields;
- tool calls создаются только typed planner-ом;
- allowlist tools/arguments и max expansion;
- no cross-tenant vector index;
- output DLP, classification labels и canary secrets;
- журналируется context/evidence digest, model/version, policy decision и cost;
- red-team/evaluation corpus покрывает exfiltration, indirect injection,
  unsupported attribution и unsafe action requests.

### 9.4. Ограничение содержания

Assistant может объяснять риски, защитные меры и результаты в пределах роли.
Он не должен раскрывать masked fields, строить необоснованную личностную
атрибуцию или выдавать пошаговые инструкции по эксплуатации чужой системы.
Для чувствительных запросов ответ может вернуть агрегат, masked identity либо
предложение открыть case с approval.

## 10. Предиктивный риск

### 10.1. Что именно прогнозировать

Нельзя выдавать одно магическое число «вероятность взлома». Нужны отдельные
модели:

- `P(observed exploitation of CVE within 30 days)`;
- `P(asset compromise within horizon | exposure and controls)`;
- conditional impact/loss distribution;
- time-to-remediation/time-to-compromise survival estimates;
- graph blast radius and dependency concentration.

EPSS уже оценивает вероятность наблюдаемой эксплуатации CVE в следующие 30
дней, но сам FIRST предупреждает, что это не полный risk score
([EPSS model](https://www.first.org/epss/model),
[EPSS user guide](https://www.first.org/epss/user-guide.html)).

### 10.2. Baseline и признаки

Начать нужно с интерпретируемого baseline:

- calibrated logistic regression и gradient-boosted trees;
- survival/hazard model для времени до события;
- monotonic constraints для признаков, где направление известно;
- rule overlay для CISA KEV, active incident и hard policy facts.

Признаки:

- CVSS v4 vector, EPSS, CISA KEV, exploit maturity and observed attacks;
- evidence quality и confidence сопоставления CPE/PURL/product version;
- internet exposure duration, protocol, authentication and reachable path;
- patch age, EOL status, asset criticality, data class;
- WAF/segmentation/MFA/EDR and other compensating controls;
- prior incidents, remediation SLA and change cadence;
- graph dependencies, privileged relationships and blast radius;
- jurisdiction/sector threat context без использования защищённых признаков как
  скрытой дискриминационной прокси.

CISA считает KEV authoritative catalog фактически эксплуатируемых уязвимостей и
рекомендует использовать его как вход приоритизации
([CISA KEV](https://www.cisa.gov/known-exploited-vulnerabilities-catalog)).
CVSS хранится вместе с vector, а не только base score
([CVSS v4](https://www.first.org/cvss/v4.0/)).

### 10.3. Калибровка

- labels берутся из подтверждённых incidents, honeypot/telemetry,
  authorized validation и remediation history;
- train/test split только по времени, дополнительно holdout по организациям;
- неизвестный outcome не объявляется отрицательным классом;
- измеряются Brier score, calibration error, PR-AUC, recall at fixed analyst
  capacity и subgroup drift;
- Platt/isotonic calibration обучается на отдельном period;
- модель сначала работает shadow mode, затем advisory, затем ограниченно влияет
  на приоритет — но не выдаёт scan approval;
- drift/feature outage автоматически откатывает на rule baseline.

### 10.4. Объяснимость

Каждая оценка хранит model/data version, horizon, top feature contributions,
evidence IDs, missing inputs, calibration band и counterfactual remediation:
«закрытие внешнего доступа» или «обновление до версии X» изменит какие признаки.
Likelyhood и impact показываются отдельно; аналитик видит диапазон, а не ложную
точность до третьего знака.

## 11. Case-bound identity resolution

Я называю этот модуль не «массовой деанонимизацией», а разрешением личности в
рамках конкретного санкционированного case. Его контур:

```text
case + legal basis + two-person approval
 -> minimal technical indicators
 -> candidate generation
 -> independent-source verification
 -> probabilistic resolution
 -> analyst review
 -> restricted identity claim
 -> retention/review/deletion
```

### 11.1. Инструменты

- Maigret/Sherlock генерируют username candidates по allow-listed public sites.
- Holehe допускается только для case-approved email verification, с низкими
  лимитами и без credential/password flows.
- Ни один hit не считается личностью; это observation о возможном account.
- Сайты, запрещающие автоматизацию, private profiles и intrusive modules
  исключаются policy.

### 11.2. Порог доказательности

Auto-link разрешён только для сильных точных идентификаторов или нескольких
независимых согласованных сигналов. Common username, avatar similarity, один IP,
общий телефонный префикс или один leak record требуют review и обычно не
достаточны. Claim хранит alternatives/contradictions, confidence и все evidence
refs.

Результат маскируется для обычных пользователей. Unmask требует case membership,
purpose и fresh approval. Raw leak/credential material, если его обработка вообще
разрешена законом и договором, находится в отдельном forensic enclave и не
попадает в общий search/LLM index.

## 12. Цифровой суверенитет и география

Нужно хранить четыре разных утверждения, не смешивая их:

1. registry/legal allocation и organization/controller;
2. BGP origin/transit и routing jurisdiction;
3. вероятный PoP/physical hosting location;
4. application/data dependency: CDN, cloud, DNS, CA, email, analytics, payment.

### 12.1. Источники сигналов

- RIR RDAP/WHOIS и delegated statistics;
- RIPE RIS, RouteViews, BGPStream, origin/AS-path и RPKI validity;
- несколько GeoIP providers с source/version;
- traceroute/latency из нескольких утверждённых vantage points;
- cloud provider public IP ranges и service tags;
- DNS A/AAAA/CNAME/NS/MX, passive history and TTL;
- TLS certificate chain/SAN/issuer/CT observations;
- HTTP headers/CDN fingerprints и organization evidence.

Даже официальный provider GeoIP предупреждает, что результат является
приближением и не должен трактоваться как точный домашний/физический адрес
([MaxMind GeoLite/GeoIP](https://dev.maxmind.com/geoip/geolite2-free-geolocation-data/)).

### 12.2. Anycast/CDN

IP geolocation CDN edge не раскрывает origin server. Anycast определяется по
разным paths/latencies/BGP views; итог — несколько candidate PoP с confidence.
Origin location либо подтверждается отдельным evidence, либо остаётся unknown.
Карта показывает dependency path и uncertainty, а не рисует ложную точку.

### 12.3. Dependency graph

`Organization -> Domain -> DNSProvider/CDN -> ASN -> Country/Jurisdiction` и
аналогичные paths получают temporal validity. Отчёт считает концентрацию,
single points of failure, foreign dependency share и альтернативы, но каждый
вывод раскрывается до наблюдений и версии справочников.

## 13. Сквозной путь `RawObservation -> Entity`

### 13.1. Acquisition

Worker сохраняет source-native bytes/records, metadata сбора, tool/profile
revision, plan/lease/authorization decision refs, artifact hashes,
sensitivity/retention. Он не канонизирует людей, компании, телефоны, severity
или связи.

### 13.2. Mapping gate

Projector проверяет:

- observation/schema/source/tool revision;
- tenant authorization and security label;
- artifact availability/hash and retention;
- exact versioned mapping and record selector;
- stable source record identity;
- output ontology schema and privacy policy.

Провал отправляет исходное observation в restricted quarantine. Сейчас файл
`config/raw_observation_mappings.yaml` downstream намеренно содержит
`mappings: []`; значит региональные профили ещё не питают entity path.

### 13.3. Safe document decoding

Добавить downstream ingestion sandbox:

- MIME sniffing по bytes, а не только extension/header;
- ZIP/libarchive limits: entries, depth, uncompressed bytes, ratio, filename,
  symlink and path traversal;
- XLSX: read-only parser, formula text без вычисления, external links/macros
  запрещены;
- RTF: bounded parser/convertor без embedded object execution;
- PDF/image OCR: Tesseract/PaddleOCR adapters с RU/UK/KK/HY/KA/FA/AR и другими
  нужными language packs;
- document conversion в isolated non-networked container, no macros/scripts;
- сохранять original artifact, extracted text, page/bbox anchors, engine/model
  digest и confidence;
- parse/OCR failure не подменять пустым «успехом».

Текущий downstream слой имеет evidence fragments и OCR placeholders, но не
подключённый production OCR backend. Это нужно считать незакрытым пунктом.

До активации scan mappings downstream также нужны отдельные schemas как минимум
для `NetworkAsset`, `NetworkService`, `TLSCertificate`, `Domain`, `Prefix`,
`ASN`, `Technology`, `VulnerabilityFinding`, `RegistryRecord`, `Tender`,
`Contract`, `CourtCase`, `SanctionEntry`, `TelegramMessage` и
`SourceDocument`. Нельзя проецировать весь feed или host snapshot в одну
`Company` только потому, что такая схема уже существует.

### 13.4. Normalization

Уже имеются normalizers для российских телефонов, ИНН checksum, email, URL,
ISO dates и пробелов. Добавить:

- E.164 с region context, сохраняя raw value;
- Unicode NFKC/casefold только в derived comparison fields;
- GOST/ICAO and jurisdiction-specific transliteration variants;
- ИИН/БИН KZ, ЄДРПОУ UA, УНП BY и другие checksum/format validators;
- локальные address/date/name patronymic rules;
- IDNA2008/punycode and public-suffix-aware domain handling;
- currency/unit/legal-form dictionaries с source/version.

Транслитерация не заменяет оригинал: она создаёт variant для matching и хранит
standard/version.

### 13.5. Extraction и resolution

Pipeline остаётся rule-first:

1. direct/regex/schema rules;
2. jurisdiction validator;
3. local NER/OCR post-processing;
4. blocking;
5. exact identity;
6. Fellegi–Sunter/fuzzy/ensemble;
7. analyst review/active learning;
8. reversible merge и append-only facts.

LLM extraction разрешена только как дорогой bounded step с structured schema,
evidence anchors и abstention; она не переписывает deterministic identifiers.

## 14. Безопасность, аудит и privacy

### 14.1. Policy stack

- OIDC/MFA — human identity;
- SPIFFE/SPIRE — workload identity и mTLS;
- Open Policy Agent/Cedar class engine — action and data policy;
- relationship authorization service — tenant/project/case memberships;
- Vault/HSM/KMS — secrets and signing keys;
- immutable audit/transparency service — accountability.

Выбор конкретного policy engine можно изменить, но decision interface и
canonical inputs должны быть vendor-neutral.

### 14.2. Аудит

Каждое accepted и rejected действие пишет:

- actor/workload, tenant/project/campaign/case/contract/purpose;
- request/plan/step/lease/policy IDs and digests;
- target/scope/egress/tool/template revisions;
- start/end/status/error class;
- reserved/actual resource and monetary usage;
- observations/artifacts produced and sensitivity;
- approvals/revocations/kill-switch epochs;
- trace ID and previous event hash.

Операционный Redis stream экспортируется через outbox в отдельный WORM audit
bucket с Object Lock/retention, дневными Merkle checkpoints и внешним
timestamp/signature. Туда попадают минимальные event/manifest/hash records, а
не raw artifacts или полная PII. Raw secrets и полная PII в audit не
допускаются; вместо них accessors/HMAC и classification.

### 14.3. TLS и redirects

- TLS verification всегда включена;
- private CA bundle versioned и ограничен tenant/source;
- self-signed leaf допускается только exact host:port + SPKI/cert pin + TTL в
  isolated test worker;
- expired certificate — отдельный risk acceptance, не global `--insecure`;
- redirects: HTTPS only, exact allowlist, max hops, DNS/scope check на каждом
  hop, no downgrade;
- при смене origin удаляются Authorization, Cookie, API keys и client-auth
  context;
- certificate and redirect chains сохраняются как bounded evidence.

### 14.4. Data protection

Для каждого поля/факта определяются:

- classification и personal/special-category flags;
- lawful basis, purpose and allowed roles;
- retention start/end and legal hold;
- masking/tokenization/encryption policy;
- correction/deletion/export/reuse rules;
- residency and permitted processing regions.

GDPR и законы стран СНГ/Ближнего Востока различаются. Код не объявляет
юридическое соответствие сам: он исполняет versioned jurisdiction policy,
утверждённую legal/data-protection владельцами. Data-subject/correction request
создаёт tombstone/suppression и пересборку projections; immutable legal audit
сохраняет минимальную запись основания операции.

Raw evidence хранится в отдельном lifecycle-managed bucket и по умолчанию не
получает WORM lock. Для него используются envelope encryption, отдельные keys
по tenant/retention cohort и проверяемое удаление/crypto-erasure. Object Lock на
raw разрешается только для явно утверждённого срока или legal hold. WORM не
означает бессрочное хранение PII: нельзя ставить общий многолетний lock «на
всякий случай». Минимальная неизменяемая audit-запись после удаления содержит
лишь hash, policy/основание и outcome.

### 14.5. Tenant isolation

- tenant scope обязателен во всех primary keys/queries/events;
- PostgreSQL RLS и separate encryption contexts;
- per-tenant object prefixes/buckets and KMS keys для high assurance;
- отдельные vector/search indices или обязательный pre-filter;
- graph gateway + subgraph policies;
- cache keys, rate limits and dedupe никогда не теряют tenant context;
- high-risk tenants могут иметь отдельный namespace/cluster/data plane.

### 14.6. Traffic confidentiality и low-noise assessment

Защита ноу-хау платформы достигается server-side execution, узким публичным
API/BFF, opaque handles, SPIFFE/mTLS, private service routing, egress mediation,
header stripping и credential injection непосредственно перед exact origin.
Клиент не получает upstream endpoints, proxy/account identifiers, SessionRef,
image/template digests или внутренние trace IDs.

Для клиентов, которым нужна автономная проверка без постоянной нагрузки на SOC,
каждый active run публикует подписанный `AssessmentRun`: plan/scope/probe digests,
окно времени, approved egress identities и ожидаемые telemetry classes.
SIEM/SOAR connector автоматически помечает точно совпавшие события как
`AUTHORIZED_ASSESSMENT` и отправляет их в отдельный поток без pager. Сырые
события не удаляются; несовпавшее событие остаётся обычным incident.

Это не равно скрытому обходу защиты. Смена proxy/account/profile после
`403/CAPTCHA/WAF`, spoofing TLS/canvas/WebGL и подавление telemetry запрещены.
Covert red-team testing, если оно требуется, существует только как отдельный
case-bound engagement с Rules of Engagement, сроком, safety contacts и
независимым oversight. Полные модели и flow приведены в
[`AUTONOMOUS_CONTROL_PLANE_TECHNICAL_SPEC_RU.md`](AUTONOMOUS_CONTROL_PLANE_TECHNICAL_SPEC_RU.md).

## 15. Хранилища

| Компонент | Роль | Не использовать как |
| --- | --- | --- |
| Redis | frontier, Streams, leases/CAS, rate/budget counters, short cache | Долговечный WORM audit или хранилище секретов |
| PostgreSQL | tenants/contracts/policy metadata, entitlements, plans, append-only facts, current inventory metadata, RLS | Массовое хранение всех banner bytes без partition/retention |
| S3/MinIO evidence buckets | content-addressed raw artifacts, WARC/JSONL batches, envelope encryption и policy lifecycle; Object Lock только по approved hold | Бессрочный WORM для всей сырой PII или query engine без catalog/index |
| S3/MinIO audit bucket | минимальные WORM audit events, manifests, hashes и transparency checkpoints | Raw evidence/body storage |
| ClickHouse | scan event/history analytics, time series, change aggregates, telemetry | Authoritative mutable case/permission database |
| Elasticsearch/OpenSearch | full-text/faceted banner/document/entity search | Источник истины или единственный ACL barrier |
| Neo4j | relationship traversal and analyst graph projection | Raw evidence store или единственный tenant boundary |
| IVRE/MongoDB | optional network-cartography read model | Canonical normalization/fact path |
| Kafka/Redpanda (при масштабе) | durable high-throughput observation/outbox bus | Approval/lease state machine |

Redis Streams достаточно для текущего масштаба control plane. Data bus нужно
добавлять после benchmark, когда retention/throughput/replay наблюдений начинают
мешать latency lease/frontier. Миграция выполняется через dual-publish и
content/idempotency IDs, а не переписыванием worker contracts.

## 16. Kubernetes и эксплуатация

### 16.1. Пулы и namespaces

- `control`: API, policy, approval, scheduler, budget, audit outbox;
- `http-workers`: official/public source adapters;
- `browser-workers`: Camoufox/session broker clients;
- `telegram-workers`: fixed-account Telethon sessions;
- `entity`: projector, OCR, cleaner, resolution workers;
- `serving`: search, graph gateway, analyst/AI APIs;
- `raw-scan`: только dedicated tainted nodes/runners;
- `data`: operators for stateful stores либо внешние managed services.

Raw packet scanning предпочтительно вынести в отдельные Linux VMs/bare-metal
runners с mTLS agent, стабильным egress и host firewall. Если он остаётся в
Kubernetes, это отдельный node pool/RuntimeClass с taints, без соседних tenant
workloads. Только эти pods получают минимальные `NET_RAW`/необходимые сетевые
capabilities; общий `privileged` и Docker socket запрещены.

Обычные workloads соответствуют Kubernetes Restricted Pod Security Standard:
non-root, read-only root filesystem, dropped capabilities, seccomp/AppArmor,
bounded volumes and service accounts
([Kubernetes Pod Security Standards](https://kubernetes.io/docs/concepts/security/pod-security-standards/)).

### 16.2. Сеть

- default-deny ingress/egress NetworkPolicy;
- Cilium/Calico или egress gateway для фактического enforcement;
- source adapters видят только свои approved origins/proxy;
- raw runners получают compiled nftables/ipset/eBPF scope и stable source IP;
- DNS resolver policy, metadata/link-local/private deny;
- Proxy Core остаётся отдельным private egress service в tailnet;
- mTLS service-to-service and separate trust domains for prod/test/raw scan.

Kubernetes NetworkPolicy требует поддерживающий её CNI и сама по себе не
заменяет application scope checks
([NetworkPolicy documentation](https://kubernetes.io/docs/concepts/services-networking/network-policies/)).

### 16.3. Масштабирование и отказоустойчивость

- KEDA/HPA по queue lag, oldest message age, latency и budget-safe concurrency;
- topology spread, anti-affinity, PodDisruptionBudget;
- graceful drain: stop claim → checkpoint → finish/cancel shard → ACK;
- idempotent producers/consumers and transactional outbox;
- PostgreSQL HA/PITR, Redis persistence/replication by deployment tier;
- object versioning/replication and restore drills;
- graph/search/ClickHouse rebuilt from facts where possible;
- SLO: admission latency, queue age, completion, observation lag, projection lag,
  opt-out propagation, cancellation time and audit export lag.

### 16.4. Helm

Текущий chart становится основой, но нужно добавить:

- CRD/config schemas для SourceProfile, ProgramAuthorization and worker pools;
- service accounts/RBAC/network policies per pool;
- SPIRE CSI/workload API integration;
- External Secrets/Vault CSI только для broker/service identities, не raw
  credentials в env;
- dedicated scanner node selector/taints/runtime class;
- KEDA ScaledObjects and disruption budgets;
- policy/audit/egress components;
- digest-pinned images and admission verification;
- private-egress overlay для уже поднятого Proxy Core.

## 17. Перевод upstream tools из quarantine

Общий promotion gate:

1. pinned source commit and immutable image digest;
2. license/SBOM/vulnerability/maintainer review;
3. typed adapter with `extra=forbid` input;
4. exact argv, no shell/eval/update/download at runtime;
5. module/template/flag allowlist and network class;
6. ExecutionPlan digest and capability mapping;
7. non-root/read-only sandbox, resources, output bounds and cancellation;
8. egress/target enforcement outside process;
9. fixtures, injection/SSRF/escape/replay/leakage tests;
10. RawObservation/provenance/artifact contract and owner runbook.

### 17.1. Axiom

Axiom — внешний provisioning/execution backend, а не обычный parser. Безопасный
режим требует durable meta-run state machine, allow-listed cloud provider,
ephemeral workers, spend reservation, SecretRef, reconciliation и guaranteed
teardown. Нельзя давать task-у cloud CLI, arbitrary image или provisioning
config. До этого Axiom остаётся quarantine.

### 17.2. reconFTW

Не запускать монолитный shell workflow. Практичный путь — разобрать нужные стадии
и сопоставить их существующим typed adapters (Amass/BBOT/Nuclei и т.д.). Сам
reconFTW остаётся reference workflow/source-only, пока каждую стадию нельзя
скомпилировать в ExecutionPlan и отдельно отменить/ограничить.

### 17.3. GitDorker

Безопасный adapter использует provider App/API, exact organizations/repositories,
approved query templates, SecretRef, central quota и restricted artifact
policy. Arbitrary dork string, public token, cloning unknown repos и автоматический
вывод найденных secrets запрещены. Findings маскируются и ведут в remediation
case, а не в общий search index.

### 17.4. BBOT/Nuclei и остальные уже зарегистрированные tools

Наличие адаптера — не завершённый promotion. Для BBOT нужен registry modules с
network/secret/resource class. Для Nuclei — template registry/digests. Для
Masscan/ZMap/ZGrab2 — compiled scan scope и scanner runner. Для OSINT tools —
site-level privacy/terms policy и restricted outputs. До появления generic
ExecutionPlan они остаются bounded adapters текущего поколения, а не исполнителями
произвольных заданий.

## 18. Конкретный план реализации

### Фаза 0. Зафиксировать текущую правду

- не менять границу RawObservation;
- сохранить IVRE query-only;
- включить все существующие security tests в CI;
- закрепить container digests и SBOM;
- добавить документ в основной review path.

**Gate:** документация не обещает global scan, SecretRef, generic lease или WORM,
пока их нет.

### Фаза 1. Identity, policy и generic lease

Изменения в этом репозитории:

- `core/contracts.py`: ActorContext, AuthorizationDecisionRef,
  ContractEntitlementRef, ApprovalRequest v2, ApprovalLease v2;
- `core/approval.py`: canonical signing, KMS/asymmetric verifier, key rotation;
- API middleware: trusted principal → tenant membership;
- policy adapter and decision log;
- global/tenant/program/campaign kill switches;
- Redis race/replay/clock-skew/crash tests;
- two-person state machine and SoD tests.

**Gate:** worker не исполняет action с чужим tenant/project/contract, expired,
revoked, modified или replayed lease.

### Фаза 2. Secret/session plane и ExecutionPlan

- Vault-compatible secret broker, one-time SecretRef and SessionRef;
- no-secret-in-Redis/log/trace integration tests;
- immutable ExecutionPlan and plan compiler;
- hardened ephemeral executor/microVM;
- per-step lease check, egress policy and cancellation;
- template/module registries and admission signatures.

**Gate:** изменённый argv/template/target/secret audience не достигает executor;
kill switch завершает process tree и сетевой доступ в установленный SLO.

### Фаза 3. Evidence lake и inventory MVP

- S3-compatible content-addressed artifact store and WORM audit export;
- observation catalog/schema registry and transactional outbox;
- PostgreSQL current inventory schema;
- ClickHouse scan history and OpenSearch/Elasticsearch index;
- bitemporal service/certificate/change projections;
- restore/rebuild and hash verification drills.

**Gate:** запрос текущего host/service отвечает без нового scan, а каждый field
раскрывается до RawObservation/artifact.

### Фаза 4. Continuous scan pilot

- ProgramAuthorization and routable scope compiler;
- IANA/BGP/opt-out inputs and snapshot digests;
- dedicated raw runner and hierarchical rate limiter;
- ZMap/Masscan → ZGrab2 pipeline;
- canary only на собственных/явно opt-in ranges;
- public intent/contact/opt-out and complaint runbook;
- затем ограниченный public pilot по одному порту и малому rate;
- LZR/ZDNS/ZLint evaluation;
- Nuclei только после derived-service gate.

**Gate:** scope subtraction, opt-out propagation, mid-run revoke, budget, PPS,
crash recovery and complaint parking доказаны end-to-end.

### Фаза 5. Источники и downstream mappings

- SourceProfile/entitlement/quota ledger;
- Telethon fixed-account worker and FLOOD_WAIT tests;
- licensed/commercial and NCANode brokers;
- source-native fixtures and active mappings;
- jurisdiction schemas/validators/transliteration;
- isolated RTF/XLSX/ZIP/OCR pipeline.

**Gate:** хотя бы по одному источнику каждого класса проходит полный путь
source → observation → mapping → fact с privacy/export tests.

### Фаза 6. Graph/search/analyst experience

- production projection outbox;
- Neo4j graph materializer and policy-aware gateway;
- full-text/faceted inventory and document search;
- temporal graph UI, evidence drawer and case workspace;
- projection rebuild/drift checks.

**Gate:** cross-tenant/case access невозможен в API, graph, search, cache и
export; rebuild даёт тот же projection root/counts.

### Фаза 7. AI и risk

- authorized RAG/GraphRAG gateway and citation validator;
- plan proposal, но без direct execution;
- prompt-injection/DLP/cross-tenant evaluation;
- EPSS/CVSS/KEV enriched baseline;
- calibrated likelihood/impact models in shadow mode;
- model/data registry, approvals and rollback.

**Gate:** unsupported claims приводят к abstention, все ответы имеют evidence,
model не может повысить свои полномочия, risk calibration проходит заранее
зафиксированные thresholds.

### Фаза 8. Quarantine promotion

- GitDorker typed adapter;
- selective reconFTW stage extraction;
- Axiom meta-run backend только после budget/cleanup proof;
- остальные tools проходят единый promotion checklist.

**Gate:** ни один promoted tool не принимает arbitrary command/URL/module и не
обходит plan, scope, lease, egress, budget или audit.

## 19. Критические архитектурные запреты

- Нельзя считать наличие договора заменой runtime scope enforcement.
- Нельзя давать background scheduler бессрочный human token.
- Нельзя проверять lease только в API; executor проверяет его сам.
- Нельзя класть secret/cookie/P12/OTP в ScrapeTask, Redis или audit.
- Нельзя запускать Nuclei по всему IPv4 одним этапом.
- Нельзя применять `robots.txt` как фиктивный контроль TCP scan; нужен opt-out.
- Нельзя смешивать raw observation и normalized entity.
- Нельзя считать IVRE/Neo4j/search index источником истины.
- Нельзя давать LLM raw Cypher, shell или direct MCP credentials.
- Нельзя связывать человека по одному username, IP или leak hit.
- Нельзя утверждать физическое размещение origin по CDN edge GeoIP.
- Нельзя разрешать raw scanner capabilities в общем multi-tenant node pool.
- Нельзя включать quarantine tool только потому, что его upstream лежит в
  `tools/`.

## 20. Итоговое целевое свойство

После выполнения плана одна human-approved программа может непрерывно обновлять
интернет-инвентарь без ручного клика на каждый shard. При этом ни один shard не
становится «безусловно доверенным»: он получает короткий подписанный lease,
точный scope snapshot, бюджет, egress и исполняемый digest; его можно остановить
через distributed revocation и сетевой kill switch.

Точечные аналитические запросы используют тот же механизм, но другой policy
class. Public routine source или утверждённый background scan получает machine
lease. Private data, identity resolution, secret use, intrusive validation и
export требуют case-bound human/two-person approval. Поэтому мощность системы
растёт через формальные capabilities и bounded plans, а не через снятие
ограничений.

### 20.1. Трассировка исходных требований

| Требование | Основные разделы |
| --- | --- |
| 1. Global continuous scan | 4.3, 5, 6.2, 16.1, фаза 4 |
| 2. Оркестратор и approval | 3.2, 4, 6, фазы 1–2 |
| 3. Регистры/API/Telegram | 7, 13, фаза 5 |
| 4. Graph correlation | 8, 12.3, фаза 6 |
| 5. AI assistant | 9, фаза 7 |
| 6. Predictive risk | 10, фаза 7 |
| 7. Case-bound identity resolution | 11 |
| 8. Sovereignty/geolocation | 12 |
| 9. RawObservation → Entity | 3.1, 13 |
| 10. Security/audit/compliance | 14 |
| 11. Databases/Kubernetes | 15–16 |
| 12. Upstream promotion | 17, фаза 8 |
| 13. Traffic confidentiality и zero-touch assessment | 14.6, 16, technical spec §§11–13 |

## 21. Основные первичные источники

- [ZMap](https://github.com/zmap/zmap) и
  [рекомендации по безопасным измерениям](https://github.com/zmap/zmap/wiki/Scanning-Best-Practices)
- [Masscan](https://github.com/robertdavidgraham/masscan)
- [ZGrab2](https://github.com/zmap/zgrab2)
- [LZR](https://github.com/stanford-esrg/lzr)
- [ZDNS](https://github.com/zmap/zdns)
- [ZLint](https://github.com/zmap/zlint)
- [Nuclei](https://github.com/projectdiscovery/nuclei) и
  [template signing](https://docs.projectdiscovery.io/templates/reference/template-signing)
- [IVRE documentation](https://doc.ivre.rocks/en/latest/)
- [RFC 9309: Robots Exclusion Protocol](https://www.rfc-editor.org/rfc/rfc9309.html)
- [IANA IPv4 Special-Purpose Registry](https://www.iana.org/assignments/iana-ipv4-special-registry/iana-ipv4-special-registry.xhtml)
- [RIPE RIS](https://ris.ripe.net/docs/)
- [RouteViews API](https://api.routeviews.org/)
- [CAIDA BGPStream](https://bgpstream.caida.org/)
- [Certificate Transparency logs](https://certificate.transparency.dev/logs/)
- [MaxMind GeoLite2](https://dev.maxmind.com/geoip/geolite2-free-geolocation-data/)
- [Vault response wrapping](https://developer.hashicorp.com/vault/docs/concepts/response-wrapping)
- [SPIFFE Workload API](https://spiffe.io/docs/latest/spiffe-specs/spiffe_workload_api/)
- [Kubernetes Pod Security Standards](https://kubernetes.io/docs/concepts/security/pod-security-standards/)
- [FIRST EPSS](https://www.first.org/epss/)
- [FIRST CVSS v4](https://www.first.org/cvss/v4.0/)
- [CISA Known Exploited Vulnerabilities](https://www.cisa.gov/known-exploited-vulnerabilities-catalog)

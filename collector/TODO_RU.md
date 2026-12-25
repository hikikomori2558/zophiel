# Исполняемый backlog развития

Статус: принят как план доработки.  
Область: только этот репозиторий и его явные wire-контракты.  
Границы: Agentic Proxy Core и upstream trees в `tools/` только читаются; нормализация остаётся в слое
извлечения сущностей.

## Как читать этот TODO

- `[x]` — функция есть в коде, проверена тестами и описана;
- `[ ]` — работа не завершена;
- `BLOCKED` — нужен внешний договор, технический контракт или решение владельца;
- `QUARANTINE` — код или source можно изучать, но нельзя включать в production.

Я не ставлю `[x]`, если есть только happy-path или флаг в `.env`. Если worker может обойти policy через
прямую запись в Redis, если секрет попадает в лог или если kill switch останавливает только UI, то эта
поебота ещё не готова.

## Неизменные условия

1. Действие запрещено по умолчанию.
2. Договор, лицензия, цель, юрисдикция и время действия входят в policy decision.
3. Любое approval ограничено конкретной capability, целью, бюджетом и TTL.
4. Worker повторно проверяет разрешение непосредственно перед side effect.
5. Изменение target, proxy, account, profile, argv, template или module меняет digest и требует нового approval.
6. Cookie, token, OTP, CAPTCHA-answer и private key не пишутся в Redis, task, audit, trace и metrics.
7. `403`, CAPTCHA, MFA и policy drift паркуют задачу; они не запускают скрытую смену маршрута или личности.
8. Выход worker-а остаётся source-native; entity normalization в него не попадает.
9. Proxy Core и `tools/` из этого backlog не патчатся.
10. У любого активного run есть отзыв, deadline, resource budget и аварийное прекращение.

## Зависимости и порядок

```text
F0 текущий fail-closed baseline
  -> F1 actor/tenant policy + ApprovalLease + audit
       -> F2 SecretRef/SessionRef + challenge state machine
            -> F3 account/proxy/browser capability brokers
                 -> F4 CAPTCHA/MFA/official private-source flows
       -> F5 typed ExecutionPlan + sandbox
            -> F6 scan authorization + kill switch + TLS policies
       -> F7 entitlements + government/licensed source profiles

F4 + F6 + F7 -> F8 downstream contract hardening and production rollout
```

F2, F3, F4, F5 и F6 нельзя включать в production, пока F1 не прошла integration/security tests.

## F0. Зафиксировать текущую базу

- [x] Определён строгий `ScrapeTask` и parser-specific streams.
- [x] Активные parser types запрещены при пустом target allow-list.
- [x] API и worker независимо проверяют цель и proxy policy.
- [x] Нет shell-запуска и произвольных CLI flags из task.
- [x] Есть timeout, process-group termination, retry, DLQ, malformed quarantine и Redis reconnect.
- [x] Есть bounded artifact capture с SHA-256 и sensitivity.
- [x] Есть `RawObservationEnvelope` и жёсткая граница с нормализацией.
- [x] CAPTCHA/WAF/rate-limit challenge паркуется, а resume требует HMAC-подписанного approval lease.
- [x] Добавить `tests/test_architecture_invariants.py`, который запрещает ontology/entity imports из parsers, workers и wrappers.
- [ ] Добавить test, что secrets не попадают во все Pydantic-контракты, audit и failure reports.
- [x] Добавить automated tests целостности `tools.lock.json` ↔ Docker `TOOL_REVISION` ↔ local git и read-only Compose mounts.
- [ ] Закрепить и проверять immutable image digests в CI/deployment.

Критерий готовности F0: baseline-тесты зелёные, все заявленные security-invariant проверки выше включены в CI,
а README не обещает больше, чем есть в коде.

## F1. Доверенная авторизация и ApprovalLease

Закрывает базовую зависимость всех 12 механизмов.

- [ ] Ввести `ActorContext`: immutable actor ID, tenant memberships, roles, authentication strength и session ID.
- [ ] Привязать API token/OIDC principal к разрешённым tenants; запретить caller-supplied tenant вне membership.
- [ ] Ввести `AuthorizationDecisionRef`: policy engine, decision ID, policy version, subject, contract, purpose и scope digest.
- [x] Ввести `OperatorApprovalRequest` и HMAC-SHA-256-подписанный `ApprovalLease`.
- [x] Привязать lease к challenge message, task ID, capability, tenant, target scope, task digest, purpose, TTL и policy version.
- [ ] Добавить явные project/campaign/resource IDs, contract/policy decision ref, budgets и nonce в signed grant.
- [x] Сделать `max_uses=1`, Redis CAS `active -> bound -> consumed` и отзыв до consumed.
- [ ] Добавить global/tenant/campaign kill switches и отзыв/остановку уже running action.
- [x] Запретить self-approval на уровне token principal: `requested_by == approver` возвращает `403` и не создаёт lease.
- [ ] Ввести separation of duties и two-person approval для active scan, private data, secret use и sandbox execution.
- [x] Писать audit events для request, grant, deny, resume, revoke и worker consume.
- [ ] Гарантировать structured redaction/DLP для свободных `purpose`/`reason` и доказать тестами,
  что raw secrets не попадают в audit.
- [ ] Сделать audit append-only с hash-chain или WORM export и записывать все rejected decisions.
- [x] Worker получает lease из Redis, проверяет HMAC, state, TTL, capability, tenant, scope и task digest, а затем атомарно погашает lease до run.
- [x] Добавить unit/API/runtime tests для подписи, tampering, fail-closed, legacy-body rejection, token-principal self-approval, deny, revoke и claim-before-run.
- [x] Добавить и прогнать на Redis 7 integration flows `approve -> bind -> claim -> consumed` и атомарный `pending -> denied` с отказом повторного deny; весь integration suite прошёл 17/17.
- [ ] Добавить отдельные Redis race tests для concurrent approve/bind/claim/revoke, replay, clock-skew, crash windows и tenant-confusion.
- [x] Добавить settings для signing key/request TTL/lease TTL и Helm/Kubernetes Secret wiring в API и workers.
- [ ] Заменить общий HMAC secret на KMS/асимметричную подпись с key ID, rotation и разделением signer/verifier.

Частичная готовность F1: challenge resume уже не доходит до worker-а без валидного lease и worker-side claim;
тот же token principal не может одобрить свой request. Фаза ещё не закрыта: token не tenant-bound и не привязан к
trusted human identity; полноценные two-person/KMS/WORM/kill-switch и production Redis concurrency tests отсутствуют.

## F2. SecretRef, SessionRef и challenge state machine

Зависит от F1. Закрывает механизм 5 и общую базу для 1, 2 и 6.

### 5. Безопасная передача cookie, CAPTCHA-ответов и других секретов

- [x] Реализовать текущие переходы: challenge `waiting_operator`; request `pending -> approved|denied`; lease `active -> bound -> consumed` и `active|bound -> revoked`.
- [ ] Добавить explicit `expired`/`reparked`/`failed`/`resolved` transitions и durable history для всех terminal decisions, включая `denied`, а не только Redis TTL/исчезновение ключа.
- [x] Сделать Redis CAS для approve, deny, bind+requeue, claim/consume и revoke.
- [ ] Добавить явную optimistic state version и idempotency key для каждого API transition.
- [ ] Ввести `SecretRef`: tenant, challenge, session, origin, consumer, TTL, one-time flag и secret-store accessor.
- [ ] Ввести `SessionRef`: непрозрачная ссылка на внешнюю доверенную сессию.
- [ ] Разделить control API и secret data plane; raw secret загружается напрямую в Vault-compatible broker.
- [x] Добавить endpoint-ы create/get approval request, approve, get/revoke lease и lease-based resume с раздельными token scopes.
- [x] Добавить `POST /approval-requests/{id}/deny` с scope `approvals:deny`, reason 8..1000 знаков, terminal-полями `denied_by`/`denied_at`/`denial_reason`, Redis CAS `DENY_REQUEST_SCRIPT` и audit `approval.deny`.
- [ ] Добавить secret-slot creation/redemption endpoint-ы.
- [x] Удалить legacy boolean из текущего API flow: `/resume` принимает только `approval_id`, а старое body получает `422`.
- [x] Удалить внутренний unsafe `RedisStreamsBroker.resume_access_challenge()`; regression test проверяет, что метод отсутствует.
- [ ] Добавить structured redaction для request/response, exceptions, traces и failure artifacts.
- [ ] Проверить mTLS/workload identity между API, broker и workers.
- [x] Добавить API tests на current request/approve/deny/resume, token-principal self-approval, fail-closed без signing key, legacy body и revoke-before-resume.
- [ ] Добавить tests на double unwrap, expired ref, wrong tenant/origin/session/consumer, log leakage и concurrent resume после появления `SecretRef`.

Критерий готовности F2: worker не может получить или повторно использовать секрет вне его lease; raw
значение отсутствует в Redis dump, audit export, logs, metrics и traces.

## F3. Брокеры аккаунтов, proxy и browser profiles

Зависит от F1–F2. Закрывает механизмы 2, 3 и 4.

### 2. Воспроизводимые browser/WAF profiles

- [ ] Ввести versioned `BrowserProfile`: browser image digest/version, engine, viewport, locale, timezone, permissions, trust bundle и proxy route.
- [ ] Привязать profile ID к `SessionRef`; запретить смену внутри сессии.
- [ ] Делать только детерминированные одобренные profile matrices; не вводить антидетект-рандомизацию canvas/WebGL/TLS.
- [ ] Сохранять profile digest, browser image digest и test-case ID в provenance.
- [ ] Смена profile после block требует нового approval.
- [ ] Протестировать isolation cookies/storage/cache между tenants и sessions.

### 3. Account/cookie/token lease pool

- [ ] Ввести `AccountLease` и состояния `available -> leased -> cooldown|quarantined|revoked`.
- [ ] Маркировать account по tenant, owner, service, role, purpose, jurisdiction и entitlement.
- [ ] Добавить fencing token, TTL, heartbeat, concurrency limit и mass revoke.
- [ ] Централизовать OAuth refresh в credential broker; worker получает только short-lived token/session ref.
- [ ] Лимитировать весь пул по договорной квоте, а не обходить rate limit сменой account.
- [ ] `401` допускает один refresh, `429` включает cooldown, `403`/challenge паркует task.
- [ ] Протестировать concurrent lease, stale fencing token, quota aggregation, credential revocation и tenant isolation.

### 4. Реестр одобренных proxy

- [ ] Ввести `ApprovedProxyRegistry`: owner, endpoint, expected egress, protocol, jurisdiction, allowed targets/tenants, capacity, validity и credential ref.
- [ ] Проверять фактический egress через операторский preflight endpoint.
- [ ] Выбирать proxy до запроса по policy/capacity, а не по тому, какой IP «прошёл» WAF.
- [ ] Привязать proxy ID к account/session/profile и запретить смену в sticky session.
- [ ] Менять proxy автоматически только при transport failure и только внутри approved list/budget.
- [ ] `403`/CAPTCHA требуют parking и нового approval на смену route.
- [ ] Запретить public/open proxies и task-supplied endpoints вне registry.
- [ ] Протестировать jurisdiction fence, DNS path, wrong egress, proxy credential leakage и route-change budget.

Критерий готовности F3: каждый networked run воспроизводится по account/profile/proxy digests; ни один из трёх
ресурсов не может смениться за спиной оператора.

## F4. CAPTCHA, MFA и официальные private-source flows

Зависит от F1–F3. Закрывает механизмы 1, 6 и 7.

### 1. CAPTCHA providers

- [ ] Сделать provider-neutral adapter `submit/poll/cancel/report`.
- [ ] Подключить 2Captcha и CapSolver только через provider registry и secret refs.
- [ ] Запретить provider call до получения `ApprovalLease(capability="captcha.solve")`.
- [ ] Показывать оператору origin, challenge type, точный перечень передаваемых третьей стороне данных и цену.
- [ ] Связать answer с exact origin/session/profile/proxy и хранить его как one-time `SecretRef`.
- [ ] В audit писать provider task ID, HMAC answer, cost, latency, approvers и outcome; raw answer не писать.
- [ ] Добавить per-tenant/provider spend cap, attempts cap, timeout, cancellation и circuit breaker.
- [ ] По умолчанию использовать polling; webhook включать только с mTLS/correlation/reconciliation.
- [ ] Протестировать provider timeout, duplicate result, expired answer, wrong session, over-budget и provider outage.

### 6. MFA

- [ ] Сделать основным flow ручное WebAuthn/push-подтверждение в той же доверенной сессии.
- [ ] Для OTP использовать one-time secret slot с коротким TTL и привязкой к account/session/challenge.
- [ ] Ограничить attempts и уважать provider lockout/cooldown.
- [ ] Не автоматизировать чтение SMS/email и не экспортировать TOTP seed в worker.
- [ ] Для machine-to-machine предпочитать официальный service account/OAuth/workload identity.
- [ ] В audit писать метод и outcome, но не OTP.
- [ ] Протестировать replay, expiry, wrong account/session, lockout, cancellation и log leakage.

### 7. OSINT и Telegram

- [ ] Ввести source classes `public`, `contracted`, `private_with_consent`.
- [ ] Для Telegram использовать только Bot API/TDLib и закреплённую учётную запись.
- [ ] Ввести allow-list chat/channel IDs, time window, message/member/media limits и permitted fields.
- [ ] Требовать two-person approval для private source/member list/personal identifiers.
- [ ] При `FLOOD_WAIT` ждать указанное время; не ротировать account.
- [ ] Запретить address-book upload, phone enumeration и discovery за пределами явного consent profile.
- [ ] Сохранять source-native Unicode/provenance; нормализацию контактов оставить downstream.
- [ ] Добавить retention/deletion/correction flow и restricted artifact policy.
- [ ] Протестировать inaccessible/private chat, revoked membership, flood wait, wrong tenant, oversized media и cancellation.

Критерий готовности F4: каждое обращение к third-party solver, MFA secret и private source имеет точный approval,
бюджет, TTL, provenance и запись outcome без сырых секретов.

## F5. Типизированный ExecutionPlan и sandbox

Зависит от F1. Закрывает механизм 10.

### 10. URL, CLI, Nuclei, BBOT и DSL

- [ ] Ввести immutable `ExecutionPlan`: binary/image digest, argv array, target digest, network policy, secret refs, resources, timeout и output limits.
- [ ] Подписывать canonical plan digest; любое изменение plan требует нового approval.
- [ ] Запретить shell/eval; запускать exact argv через existing shell-free runner.
- [ ] Запускать в ephemeral hardened container или microVM: read-only root, non-root, no Docker socket/host mounts, dropped capabilities, seccomp/AppArmor и cgroups.
- [ ] Сделать default-deny egress, DNS/connect-time scope checks, metadata/link-local/private-range deny вне явного scope.
- [ ] Для Nuclei разрешать только pinned/signed templates; `code`, `headless`, `file`, remote URL и auto-update выключить по умолчанию.
- [ ] Для BBOT завести allow-list modules/presets с network class, dependencies и secret requirements.
- [ ] Компилировать DSL в AST/IR с allow-listed host calls, bounded loops/steps/memory; никакого `eval`.
- [ ] Ограничить CPU, RAM, PIDs, disk, stdout/stderr, artifacts, wall time и network bytes.
- [ ] Добавить supply-chain verification и SBOM/attestation для image, binary, templates и modules.
- [ ] Протестировать command injection, symlink/hardlink escape, fork bomb, disk/output bomb, SSRF, DNS rebinding, metadata access и cancellation.

Критерий готовности F5: ни один байт неутверждённого argv/template/module не доходит до executor; выход за
пределы sandbox/scope запрещён технически, а не только текстом в UI.

## F6. Сканирование и TLS policy

Зависит от F1 и F5. Закрывает механизмы 11 и 12.

### 11. Masscan, ZMap, ZGrab2 и Nuclei

- [ ] Ввести `ScanAuthorizationScope`: contract, exact CIDRs/domains, exclusions, ports/protocols, time window, PPS, concurrency, max hosts/runtime и approved egress.
- [ ] Сделать scope compiler: containment, set subtraction, special-range deny, exact target count и scanner-specific allow/block files.
- [ ] Для domains фиксировать A/AAAA на approval; CDN/third-party IP исключать без отдельного scope.
- [ ] Разделить run на discovery -> manual/sample verification -> ZGrab2 -> Nuclei.
- [ ] Разрешать ZGrab2 только для discovered `IP:port:protocol` из того же lease.
- [ ] Разрешать Nuclei только для derived HTTP services и approved template digests.
- [ ] Делить большие цели на bounded shards; перепроверять lease/revocation перед каждым shard.
- [ ] Добавить pause/resume/cancel API, cancellation stream и прекращение всей process group.
- [ ] Добавить live progress: targets sent/completed, errors, PPS, egress, exclusions, current shard и remaining budget.
- [ ] Автоматически парковать run при complaint signal, route change, abnormal error rate, policy drift и deadline.
- [ ] Raw workers держать на отдельных Linux nodes с egress ACL; не давать им Docker socket и общий secret mount.
- [ ] Протестировать partial-overlap rejection, IPv6, exclusions, DNS drift, revoke mid-shard, process descendants, output bounds и crash recovery.

### 12. TLS и redirects

- [ ] Ввести versioned `TlsPolicy`: tenant/source, exact host/port, trust bundle digest, hostname rules, optional SPKI pin, validity и approvers.
- [ ] Изолировать private/test CA per tenant/source; не менять global OS trust store.
- [ ] Для leaf self-signed разрешать exact SPKI/certificate pin только в isolated test worker и с TTL.
- [ ] Не вводить глобальный `--insecure`; expired-certificate test оформлять как узкое risk acceptance.
- [ ] Сохранять hostname/SAN, key-usage и pin checks даже в expired-cert test.
- [ ] mTLS client key передавать только как short-lived `SecretRef`, предпочтительно из HSM/KMS.
- [ ] Ввести redirect allow-list: HTTPS only, exact host/port, max hops, no downgrade и full scope/SSRF check на каждом hop.
- [ ] Удалять Authorization/cookies/client-auth context при смене origin; mutating POST не redirect-ить автоматически.
- [ ] Сохранять certificate chain, validation outcome и redirect chain как bounded evidence.
- [ ] Протестировать wrong hostname, expired pin, CA crossover, redirect loop, DNS rebinding, origin change, credential stripping и downgrade.

Критерий готовности F6: scanner не может выйти за exact compiled scope, отзыв останавливает run, а TLS-исключение
нельзя применить к другому host/port/tenant.

## F7. Правила источников и лицензий

Зависит от F1; private/form secret flows также зависят от F2. Закрывает механизмы 8 и 9.

### 8. Интерактивные государственные формы

- [ ] Закрепить порядок выбора: official API -> official bulk/export -> documented UI -> manual/quarantine.
- [ ] Расширить `SourceProfile`: exact origin/path/method, documented schema, access, rate, license, side-effect class, DOM/API revision, retention и sensitivity.
- [ ] Не превращать private XHR, найденный в DevTools, в «API» без официального контракта.
- [ ] Разделить `form.read/search/download/submit`; submit требует preview/diff, stronger approval и idempotency key.
- [ ] Получать CSRF естественно в той же session; не replay-ить его между sessions.
- [ ] При DOM/schema drift, новой CAPTCHA/MFA/consent парковать или quarantine; не гадать селекторы.
- [ ] Хранить bounded screenshot/HAR hashes с redaction и source-native response artifacts.
- [ ] Протестировать duplicate submit, stale CSRF, DOM drift, unexpected side effect, redirect, challenge и cancellation.

### 9. Платные и лицензируемые реестры

- [ ] Ввести `Entitlement`: contract/license, tenant/users, purpose, query/field rights, territory, budgets, cache/retention/export/reuse/attribution rules и expiry.
- [ ] Проверять entitlement перед каждым provider call; credential lease привязать к entitlement.
- [ ] Писать usage ledger: entitlement, provider request ID, query HMAC/encrypted query, record count, cost, classification и artifact IDs.
- [ ] Применять license-driven cache/retention/export policy; не делить cache между tenants без явного разрешения.
- [ ] Expiry/revocation автоматически запрещают новые запросы, отзывают credential leases и запускают contract-driven deletion.
- [ ] Сделать reconciliation/report export для поставщика и внутреннего compliance.
- [ ] Протестировать expired/revoked entitlement, over-budget, forbidden field/export, wrong tenant, retention deletion и provider reconciliation.

Критерий готовности F7: ни один запрос не уходит к source без активного SourceProfile/Entitlement; side effect, reuse и
удаление проверяются tests и audit ledger.

## F8. Production rollout и граница с entity layer

Зависит от всех включаемых фаз.

- [ ] Расширить `RawObservationEnvelope` только versioned полями authorization decision/entitlement/execution plan refs; не класть их в `raw_data`.
- [ ] Согласовать с downstream projector поддерживаемую envelope version и политику unknown-version quarantine.
- [ ] Включать новые capabilities поочерёдно: dark launch -> test tenant -> approved pilot -> production.
- [ ] Добавить dashboards/SLO для approval latency, lease rejection, challenge age, secret redemption, spend, rate limits, cancellation latency и audit lag.
- [ ] Добавить alerts на cross-tenant denial, invalid signature, replay, secret leakage detector, scope violation, kill-switch failure и audit export failure.
- [ ] Провести threat model, abuse-case review, DPA/license review, restore/DR test и incident exercise.
- [ ] Закрепить rollback: disable capability, revoke leases, drain workers, preserve audit/evidence, restore previous schema consumers.
- [ ] Обновить runbook, DevOps/deploy docs и input/output catalog перед production gate.

Критерий готовности F8: capability имеет владельца, SLO, dashboard, alert, runbook, rollback, retention policy, security tests и подписанный
межсервисный контракт.

## F9–F14. Расширение до enterprise intelligence platform

Целевая архитектура, подробные контракты и обоснование порядка находятся в
[`docs/ENTERPRISE_INTELLIGENCE_PLATFORM_ARCHITECTURE_RU.md`](docs/ENTERPRISE_INTELLIGENCE_PLATFORM_ARCHITECTURE_RU.md).
Эти фазы начинаются только после соответствующих gates F1, F5, F6 и F8; наличие
отдельного scanner adapter не является разрешением перескочить security foundation.
F9–F14 описывают межрепозиторные integration gates. Пункты схем, OCR,
normalization, resolution и fact projections реализуются и отдельно трекаются в
репозитории извлечения сущностей; этот репозиторий поставляет только wire contract,
fixtures/provenance и проверку совместимости.

```text
F6 + F8 -> F9 continuous inventory --------+
F7 + F8 -> F10 sources and mappings --------+-> F11 projections -> F12 AI/risk/sovereignty
F5 + F6 -> F13 tool promotion (по одному tool, независимо от F12)
F1 + F2 + F8 -> F14 traffic confidentiality/assessment correlation
```

### F9. Program authorization и центральный internet inventory

- [ ] Ввести `ProgramAuthorization`, `AuthorizationDecisionRef`,
  `ExecutionReceipt` и generic capability taxonomy.
- [ ] Собрать versioned Target Universe из IANA, multi-collector BGP/RIR/RPKI,
  opt-out и operator/legal exclusions; quarantining новых/invalid/leak routes;
  применять один digest в scanner и egress firewall.
- [ ] Реализовать durable recurring campaign, bounded shards, coverage ledger,
  pause/cancel/revoke и hierarchical rate limits.
- [ ] Соединить ZMap/Masscan -> optional LZR -> ZGrab2/ZDNS/TLS enrichment;
  Nuclei запускать только по derived services и signed safe template bundle.
- [ ] Поднять lifecycle-managed content-addressed raw evidence lake, отдельный
  минимальный WORM audit/manifest export, bitemporal host/service/certificate
  inventory и change history.
- [ ] Запустить canary на собственных/opt-in ranges, затем ограниченный public
  pilot со стабильным egress, публичным intent/contact и opt-out SLA.

Критерий готовности F9: любой current-state результат раскрывается до
`RawObservation`/artifact, а scope/opt-out/revoke/budget технически останавливают
конкретный shard и его egress.

### F10. Source framework и production mapping gate

- [ ] Ввести исполняемые классы `official_open`, `licensed_commercial`,
  `authorized_private`, `public_web` и общий entitlement/quota/cache ledger.
- [ ] Добавить Telethon fixed-account worker без ротации account и с корректным
  `FLOOD_WAIT`, channel allowlist, SessionRef и private-data approval.
- [ ] Изолировать NCANode signer и typed facades для mcp-egrul/FSSP/ru-egrul
  после проверки официального/лицензированного backend.
- [ ] Добавить downstream schemas/mappings для network и regional records;
  активировать их только с fixtures, golden tests и policy decisions.
- [ ] Добавить jurisdiction validators, GOST/ICAO transliteration и sandboxed
  RTF/XLSX/ZIP/OCR ingestion.

Критерий готовности F10: по одному источнику каждого класса проходит полный
source -> observation -> mapping -> append-only fact path с privacy/export tests.

### F11. Search, analytics и graph projections

- [ ] Оставить PostgreSQL object/fact path источником истины; построить
  idempotent outbox projections в ClickHouse, OpenSearch/Elasticsearch и Neo4j.
- [ ] Ввести graph query gateway с tenant/project/case/security predicates,
  bounded traversal и sensitive-read audit.
- [ ] Сделать temporal graph/search UI, evidence drawer, review queue и
  projection rebuild/drift verification.

Критерий готовности F11: read models полностью пересобираются из фактов, а
cross-tenant/case доступ невозможен в graph, search, cache и export.

### F12. AI, predictive risk и digital sovereignty

- [ ] Поднять read-only RAG/GraphRAG gateway с ACL-before-retrieval, citations,
  abstention, prompt-injection/DLP evaluation и plan proposal без execution.
- [ ] Добавить CVE/CVSS/EPSS/KEV enrichment и калиброванные likelihood/impact
  модели в shadow mode с model/data registry и rollback.
- [ ] Построить temporal GeoIP/BGP/RDAP/traceroute/TLS/cloud dependency claims с
  uncertainty; не выдавать CDN edge за origin.
- [ ] Ограничить identity attribution case-bound two-person approval,
  independent-source verification, masking и short retention.

Критерий готовности F12: AI не может повысить полномочия или вызвать executor,
каждый аналитический/рисковый вывод имеет evidence и model/policy version.

### F13. Promotion upstream tools

- [ ] Ввести единый `ToolManifest`: pinned digest/SBOM/license, typed input,
  capability, exact argv, module/template allowlist, egress, secrets, budgets,
  cancellation и artifact schema.
- [ ] GitDorker включать только как exact-scope provider API adapter с SecretRef
  и redaction; глобальный dorking запрещён.
- [ ] reconFTW разложить на child ExecutionPlans существующих adapters; не
  запускать монолитный shell workflow.
- [ ] Axiom оставить quarantine до durable provider driver, spend reservation,
  reconciliation, short credential leases и guaranteed teardown.
- [ ] Прогнать каждый promoted tool через sandbox/scope/SSRF/replay/leakage/
  output-bomb/cancellation tests и canary rollout.

Критерий готовности F13: promoted tool не принимает arbitrary command, URL,
module или template и не обходит plan, scope, lease, egress, budget и audit.

### F14. Traffic confidentiality и zero-touch assessment

- [x] Добавить строгие `AssessmentRunManifest`, `AssessmentTelemetryEvent` и
  `AssessmentCorrelationResult`, HMAC signer baseline и fail-closed correlator
  с проверками tenant/time/egress/scope/telemetry/revocation/event budget.
- [ ] Опубликовать только versioned product API/BFF; worker/control/graph/source
  services оставить private `ClusterIP` без внешнего ingress.
- [ ] Ввести opaque 256-bit handles с tenant/actor/audience/TTL/max-use/fence
  binding вместо раскрытия внутренних IDs, endpoint-ов и connector names.
- [ ] Развернуть SPIFFE/SPIRE и method-level mTLS authorization для policy,
  scheduler, workers, brokers, egress и evidence services.
- [ ] В egress mediator независимо проверять exact origin, scheme, port, SNI,
  DNS/IP, redirect, TLS trust bundle, response size и route-handle binding.
- [ ] Строить upstream requests с нуля: удалять forwarding/internal headers,
  добавлять source credential только broker-ом непосредственно перед exact origin,
  направлять `Set-Cookie` только в Session Broker.
- [ ] Ввести подписанный `AssessmentRun` manifest и SIEM/SOAR correlation API:
  scope/probe/time/egress/telemetry digests, KMS signature и revocation epoch.
- [ ] Автоматически маркировать только точные совпадения как
  `AUTHORIZED_ASSESSMENT`; сохранять raw telemetry и направлять несовпадения в
  обычный incident path.
- [ ] Реализовать режимы `PASSIVE_INVENTORY`, `LOW_IMPACT_ACTIVE` и
  `DETECTION_VALIDATION`; covert red-team оставить отдельным case/ROE контуром.
- [ ] Доставлять подписанные coverage/results sponsor/compliance стороне и
  писать в WORM все pause/kill/correlation-rule changes с separation of duties.
- [ ] Добавить tests на forged assessment header, replay manifest, wrong egress,
  partial scope match, cross-tenant handle, internal API leakage, cookie/header
  leakage, correlation false positive/negative и local-admin tampering.

Критерий готовности F14: клиентский SOC не сопровождает каждый run вручную;
известные события автоматически коррелируются, но raw telemetry остаётся
доступной, любой выход за подписанный manifest становится обычным инцидентом, а
клиент не видит внутренние API, credentials, topology и adapter implementation.

## Матрица 12 механизмов

| № | Механизм | Фаза | Основные зависимости | Текущий статус |
| ---: | --- | --- | --- | --- |
| 1 | CAPTCHA providers | F4 | F1, F2, F3 | есть parking + approval resume; provider adapters нет |
| 2 | Browser/WAF profiles | F3 | F1, F2 | не реализовано |
| 3 | Account/cookie/token pool | F3 | F1, F2 | не реализовано |
| 4 | Approved proxy rotation | F3 | F1, F2, Proxy Core contract | есть allow-list endpoint-ов, нет registry/rotation |
| 5 | Cookie/CAPTCHA secret API | F2 | F1, secret broker | approval control plane есть; `SecretRef`/secret plane нет |
| 6 | MFA | F4 | F1, F2, F3 | есть approval resume, но OTP/WebAuthn secret flow нет |
| 7 | OSINT/Telegram/private data | F4 | F1, F2, entitlement | есть часть OSINT adapters, нет Telegram/private-source contract |
| 8 | Government forms | F7 | F1, SourceProfile, при секретах F2 | есть строгий regional API worker, нет form submit flow |
| 9 | Licensed registries | F7 | F1, entitlement store | нет полного entitlement ledger |
| 10 | URL/CLI/template/module/DSL | F5 | F1, sandbox | есть shell-free allow-listed adapters, нет arbitrary execution |
| 11 | Bounded active scanning | F6 | F1, F5 | есть domain/CIDR gate, нет contract scope/compiler/kill switch |
| 12 | TLS and redirects | F6 | F1, F5 | есть strict TLS и limited regional redirect, нет general policy object |

## Definition of Done для любого пункта

Пункт можно закрыть, только если:

- [ ] есть strict versioned input/output contracts и migrations;
- [ ] API и worker-side enforcement дают одинаковое fail-closed решение;
- [ ] есть unit, integration, failure, replay, cancellation и tenant-isolation tests;
- [ ] секреты не утекают в logs/traces/Redis/artifacts;
- [ ] есть audit решения и outcome с корреляцией;
- [ ] есть resource, request, cost, time и output budgets;
- [ ] есть revoke/cancel/expiry и проверенный rollback;
- [ ] есть metrics, alert, SLO и operator runbook;
- [ ] обновлены system overview, input/output и deployment docs;
- [ ] изменение не добавляет normalization в workers и не ломает `RawObservationEnvelope` без новой версии.

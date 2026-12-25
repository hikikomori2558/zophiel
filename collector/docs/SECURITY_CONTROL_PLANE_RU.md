# Security control plane: challenge и operator approval

Статус: точное описание текущей реализации.  
Текущая capability: `challenge.resume`.  
Криптография: HMAC-SHA-256 с общим `APPROVAL_SIGNING_KEY`.  
Важно: это уже рабочий fail-closed control plane, но ещё не универсальная модель полномочий.

## Зачем эта штука нужна

Я не хочу, чтобы один boolean в JSON превращался в право на повторный запуск. Поэтому я разделил:

- факт challenge;
- запрос оператору с явной целью;
- выдачу короткоживущего подписанного разрешения;
- атомарную привязку разрешения к одному Redis message;
- повторную проверку и погашение в worker до запуска parser-а;
- аудит каждого успешного этапа.

Если эта прослойка не может доказать, что lease относится именно к этой задаче и этому message, worker не
запускается.

## Объекты контракта

### `AccessChallenge`

Это припаркованная задача. Она находится в `scraper:access-challenges`, имеет состояние
`waiting_operator`, тип `captcha`, `rate_limit` или `access_challenge`, TTL и bounded artifacts. Сырой CAPTCHA-
ответ, cookie или OTP в модель не входят.

### `OperatorApprovalRequest`

Запрос несёт:

- `request_id`, `challenge_message_id`, `task_id`, `tenant_id`;
- `capability`, сейчас только `challenge.resume`;
- `target_scope` и `task_digest`;
- явную `purpose`;
- pseudonymous `requested_by` — SHA-256 fingerprint API-токена;
- requested TTL, время создания/истечения и state.

Модель знает states `pending`, `approved`, `denied`, `expired`. API реализует два terminal transition из
`pending`: в `approved` с выдачей lease или в `denied` без lease. Для `denied` обязательны `denied_by`,
`denied_at` и `denial_reason`; approval-поля в этом state запрещены. Expiry в обычном случае всё ещё
выражается удалением Redis-ключа по TTL, а не сохранённым terminal record `expired`.

### `ApprovalLease`

В signed grant входят:

- approval/request/challenge/task/tenant IDs;
- capability, target scope, task digest и purpose;
- approver fingerprint и `policy_version="approval-v1"`;
- issuance/expiry, `max_uses=1` и `signature_algorithm="hmac-sha256"`.

HMAC покрывает immutable grant. Он сознательно не покрывает online-поля:

- `state`;
- `bound_stream_message_id`;
- `consumed_at`;
- `revoked_at`, `revoked_by`, `revoke_reason`;
- само поле `signature`.

Целостность grant даёт HMAC, а целостность online state зависит от Redis ACL, TLS, CAS-скриптов и запрета
прямой записи. Redis здесь — часть trusted computing base, а не просто безобидная очередь.

### `ApprovalBinding`

В resumed `ScrapeTask` попадает только несекретная привязка: approval ID, capability, task digest и expiry. HMAC и
полный lease worker получает из Redis и проверяет отдельно.

## Как вычисляется `task_digest`

`approval_task_digest()` берёт canonical JSON всего `ScrapeTask`, кроме:

- `attempt`, потому что resume сбрасывает его;
- `approval`, потому что binding добавляется после решения.

Всё остальное — task ID, tenant/project/campaign, target, parser, payload, headers, proxy/session, deadline и другие поля — попадает
под SHA-256. Изменение payload или маршрута ломает привязку; обычный reset attempt её не ломает.

## Точные state machines

### Challenge

```text
worker detects barrier
  -> AccessChallenge(waiting_operator) in scraper:access-challenges
  -> approval flow or TTL deletion
```

Challenge не меняет state внутри stream entry. При resume entry атомарно удаляется, а задача появляется в
parser-specific stream.

### Approval request

```text
pending -> approved
pending -> denied
pending -> key disappears on TTL
```

Approve и deny конкурируют за один `pending`: Redis CAS разрешает только один transition. После
`denied` выдать lease или повторно изменить решение нельзя. `expired` остаётся в enum, но обычный TTL-
flow не записывает этот terminal state.

### Approval lease

```text
active --CAS bind+requeue--> bound --worker CAS claim--> consumed
active ---------------------- revoke --------------------> revoked
bound ----------------------- revoke --------------------> revoked

active | bound | consumed | revoked -> key disappears on TTL
```

Отзыв consumed lease запрещён. Если claim повторился для того же `bound_stream_message_id`, Lua считает его
идемпотентно успешным. Это запрещает перенос lease на другое message, но не гарантирует exactly-once после
падения worker-а.

## Полный поток

```text
1. worker -> park challenge + ACK old working message
2. operator -> create approval request
3. operator -> deny request; flow stops without lease
   or approver -> approve request
4. API -> sign immutable grant; Redis CAS stores approved request + active lease
5. operator -> resume with approval_id
6. API -> verifies HMAC/state/TTL/task binding
7. Redis CAS -> XADD resumed task + XDEL challenge + active->bound
8. worker -> checks circuit/rate gates; denial re-parks task without consuming lease
9. worker -> fetches lease and repeats all bindings
10. Redis CAS -> bound->consumed for exact stream message
11. worker -> audit approval.consume -> parser run
12. success -> result publish -> task ACK
    failure -> no automatic task retry for approval-bound task
```

После claim runtime сознательно делает approval-bound failure non-retryable. Но Redis Streams остаётся at-least-once: падение после
side effect и до ACK может вернуть то же message другому worker-у. Parser или внешний API всё равно должны быть idempotent либо
иметь execution receipt.

## Control API

| Endpoint | Scope | Вход | Результат |
| --- | --- | --- | --- |
| `GET /access-challenges` | `challenges:read` | `count=1..500` | непросроченные challenges |
| `POST /access-challenges/{id}/approval-requests` | `challenges:request-approval` | `purpose`, `lease_ttl_seconds` | pending request, `201` |
| `GET /approval-requests/{id}` | `approvals:read` | path ID | request |
| `POST /approval-requests/{id}/approve` | `approvals:approve` | `{"approved": true}` | active signed lease |
| `POST /approval-requests/{id}/deny` | `approvals:deny` | `{"reason": "..."}` | denied request, lease не выдаётся |
| `GET /approval-leases/{id}` | `approvals:read` | path ID | lease вместе с online state |
| `POST /approval-leases/{id}/revoke` | `approvals:revoke` | `reason` | `204` |
| `POST /access-challenges/{id}/resume` | `challenges:resume` | `approval_id` | old/new stream IDs |

Старое body `{"authorized_session_confirmed": true}` больше не является частью API и получает `422`.
Незащищённый broker entrypoint также удалён: в `RedisStreamsBroker` нет `resume_access_challenge()`, есть только
`resume_access_challenge_with_approval()`.

Каждый endpoint проверяет bearer-token scope. `API_TOKEN` даёт legacy `admin`; `API_TOKENS` позволяет разнести scopes.
Сейчас token не привязан к tenant, human identity или authentication assurance. API сравнивает
`requested_by` и approver actor fingerprint и технически запрещает одобрение того же request тем же token principal,
даже если token имеет оба scope. Это не two-person enforcement: один человек всё ещё может владеть
двумя разными tokens, а trusted human-bound identity нет.

## Redis CAS и ключи

| Данные | Redis key/stream | Время жизни |
| --- | --- | --- |
| Challenge | `scraper:access-challenges` | challenge TTL + bounded stream |
| Request | `scraper:approval-request:<request_id>` | до request expiry |
| Lease | `scraper:approval-lease:<approval_id>` | до lease expiry |
| Resumed task | `scraper:tasks:<parser_type>` | обычный stream lifecycle |
| Audit | `scraper:audit` | до stream trimming/retention |

Пять Lua-скриптов закрывают race-окна:

- `APPROVE_REQUEST_SCRIPT` проверяет `pending` и в одной операции записывает approved request и active lease;
- `DENY_REQUEST_SCRIPT` проверяет exact request ID, `pending` и Redis time/expiry, затем атомарно записывает
  denied request с оставшимся TTL и не создаёт lease;
- `BIND_APPROVAL_AND_REQUEUE_SCRIPT` проверяет approval ID/signature/state, размещает task, удаляет challenge и ставит `bound`;
- `CLAIM_APPROVAL_SCRIPT` сверяет exact stream message и ставит `consumed`;
- `REVOKE_APPROVAL_SCRIPT` атомарно ставит `revoked`, но отказывается менять consumed lease.

API и worker также проверяют Pydantic-контракт, HMAC, TTL и task bindings до Lua. Lua не заменяет эти
проверки, а закрывает конкурентный transition.

## Аудит

| Action | Actor | Когда пишется |
| --- | --- | --- |
| `approval.request` | token fingerprint | request успешно сохранён |
| `approval.grant` | token fingerprint | request атомарно перешёл в approved и lease выдан |
| `approval.deny` | token fingerprint | request атомарно перешёл в denied; операторская причина записана как есть |
| `access_challenge.resume` | token fingerprint | task привязана и вернута в queue; часть mismatch-ошибок также логируется |
| `approval.revoke` | token fingerprint | lease отозван |
| `approval.consume` | worker ID | worker атомарно погасил lease до parser run |

В штатных metadata есть request/approval/challenge/task/message IDs, capability, target scope, task digest,
expiry и outcome; выделенных полей для raw cookie, OTP и CAPTCHA-answer нет. Входные approval-модели
запрещают незаявленные JSON-поля. При этом `purpose`, deny/revoke `reason` — свободный текст без
content-DLP: оператор пока технически может сам вставить туда секрет, и именно поэтому redaction-тесты
ниже остаются незакрытым backlog-ом.

Честные ограничения:

- GET-операции не аудируются;
- не каждый rejected HTTP path публикует audit event;
- Redis Stream ограничивается `REDIS_AUDIT_MAXLEN`, по умолчанию 1 000 000;
- это не WORM, не hash-chain и не независимый compliance archive.

## Ключ и deployment

`APPROVAL_SIGNING_KEY` должен содержать не менее 32 байт. Без него approval endpoint-ы fail closed. Ключ нужен API для
подписи и worker-ам для проверки:

- `.env.example` описывает key и TTL settings;
- reference Kubernetes Secret и manifests подают key в control API, Camoufox и regional worker;
- Helm подаёт один secret key в API и каждый worker pool;
- request/lease TTL задаются через `APPROVAL_REQUEST_TTL_SECONDS` и `APPROVAL_LEASE_MAX_TTL_SECONDS`, оба от 60 до 3600 секунд.

Placeholder из `secret.example.yaml` не годится для запуска. Нужен случайный операторский secret и жёсткие Secret/Redis
ACL. Смена HMAC key сразу инвалидирует неистёкшие lease; key ID и overlap-rotation пока нет.

## Инварианты, которые уже обеспечены

1. API не выдаёт lease без signing key.
2. Lease не может жить дольше challenge и configured maximum TTL.
3. Approve повторно сверяет текущий challenge с request.
4. Resume повторно проверяет HMAC, state, expiry и task/challenge bindings.
5. Bind, requeue и удаление challenge атомарны.
6. Worker ещё раз проверяет grant и погашает его до parser run.
7. Invalid/revoked/expired/mismatched lease не запускает worker и не retry-ится скрыто.
8. Один lease нельзя перенести на другую task/message.
9. Legacy boolean API flow отвергается.
10. Approval schema не имеет secret-полей, а незаявленные поля получают `422`; свободный текст пока
    требует операторской дисциплины и не считается secret data plane.
11. Тот же token principal не может одобрить созданный им request.
12. Deny атомарно фиксирует terminal `denied`, не выдаёт lease и не позволяет последующий approve.

## Угрозы и оставшиеся дыры

| Угроза | Что есть сейчас | Что ещё нужно |
| --- | --- | --- |
| Подмена immutable grant | HMAC и constant-time compare | KMS/асимметричная подпись с key ID/rotation |
| Компрометация worker | Worker только проверяет в коде, но имеет общий HMAC key | Разделить signer/private key и verifier/public key; workload identity |
| Прямая запись в Redis | HMAC защищает grant, CAS защищает normal transitions | Redis TLS/ACL, network isolation, audit/admin separation; online state сейчас не подписан |
| Кража API token | Scoped bearer tokens и constant-time compare | OIDC/mTLS/WebAuthn, short sessions, tenant membership, human actor identity |
| Self-approval | API запрещает `requested_by == approver` на уровне token fingerprint | Human-bound identity, OIDC/mTLS/WebAuthn и полноценная two-person policy; один человек может иметь два token |
| Cross-tenant approval | Tenant/task покрыты digest и lease checks | Principal пока не tenant-bound; нужен trusted policy decision |
| Replay на другую task/message | Task digest + bound stream message + CAS | Добавить formal nonce/replay ledger и integration race tests |
| Crash после side effect до ACK | Same-message claim идемпотентен | Exactly-once не обещан; нужен execution receipt/idempotency источника |
| Expiry/revoke во время run | Проверка до run | Worker не перепроверяет lease во время run; consumed lease нельзя отозвать |
| Rate/circuit gate после resume | Gate проверяется до claim; отказ повторно паркует task | Старый bound lease живёт до TTL; для нового resume нужен новый request/lease |
| Потеря audit | Redis stream и correlation IDs | WORM export, hash chain, audit every denial и read |
| Secret leakage | Нет dedicated secret fields; undeclared JSON fields получают `422` | Свободные `purpose`/`reason` ещё не имеют DLP; нужны `SecretRef`, one-time unwrap и structured redaction tests |

Ещё одна важная граница: approval пока защищает только возобновление припаркованного challenge. Обычная
задача без `ApprovalBinding` не требует lease и проходит через существующие target/proxy/admission gates. Это не общий
authorization layer для всех capabilities.

## Что проверено тестами

Сейчас есть tests на:

- стабильный task digest при reset attempt и его смену при tampered payload;
- HMAC tampering и minimum key length;
- валидацию timestamps/state;
- API request/get/approve/resume happy path;
- API явного deny: `pending -> denied`, поля actor/time/reason, аудит `approval.deny`, отсутствие lease и отказ approve после deny;
- отказ self-approval для того же token principal с `403` и rejected `approval.grant` audit;
- `422` для незаявленного secret-подобного поля в approval/resume body;
- отказ без signing key;
- отказ legacy boolean body;
- отсутствие unsafe `RedisStreamsBroker.resume_access_challenge()`;
- revoke-before-resume;
- worker fail-closed при rejected claim;
- порядок `claim -> audit -> run -> ACK`;
- re-park без claim при rate-limit gate после resume;
- реальный Redis 7 flow `approve -> bind -> claim -> consumed`;
- реальный Redis CAS deny: первый `pending -> denied` успешен, повторный deny отвергается.

Текущий Redis integration suite прошёл 17/17, включая atomic denial test. Отдельные race tests для одновременных approve/bind/claim/revoke,
clock skew, crash windows, replay и tenant confusion ещё остаются backlog-ом.

## Операторские правила до закрытия backlog

1. Выдавать request/approve/deny/resume/revoke scopes разным tokens и людям; token-level запрет self-approval не заменяет эту меру.
2. Не использовать `API_TOKEN` admin для повседневной работы.
3. Не передавать raw cookie, OTP, CAPTCHA-answer или account secret в `purpose`, headers или payload.
4. Держать lease TTL минимальным; не ставить 3600 просто «чтобы не мешало».
5. Отзывать active/bound lease до worker claim; после consume останавливать worker/deployment отдельно.
6. Закрыть Redis от внешней сети и не давать parser-ам произвольный write к approval keys.
7. Заменить все placeholders в Secret manifests до любого запуска.

Порядок вызовов для оператора описан в [`OPERATIONS_RU.md`](OPERATIONS_RU.md), точные JSON-входы/выходы — в
[`INPUTS_OUTPUTS_RU.md`](INPUTS_OUTPUTS_RU.md), а оставшиеся работы — в [`../TODO_RU.md`](../TODO_RU.md).

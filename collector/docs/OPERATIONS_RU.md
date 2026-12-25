# Эксплуатация системы

Статус документа: инструкция оператора для текущей реализации. Если текст расходится с кодом,
истиной считаются контракты в `src/scraper_orchestration/core/contracts.py` и фактическая конфигурация
развёртывания. Я специально не описываю будущие функции как уже работающие.

## Что я здесь построил

Я написал эту прослойку, чтобы принимать разрешённые задания на сбор данных, ставить их в очередь,
отдавать строго определённому пулу воркеров и публиковать исходные наблюдения без попытки угадать
сущности. Нормализация людей, организаций, адресов и связей находится в следующем слое системы.

Рабочий путь выглядит так:

```text
оператор или доверенный клиент
  -> Control API
  -> frontier
  -> parser-specific Redis Stream
  -> изолированный worker
  -> source-native результат + артефакты
  -> scraped:validated
  -> отдельный projector/entity-extraction layer
```

Эта поебота с отдельными очередями, DLQ и артефактами нужна не для красоты. Она не даёт тяжёлому
сканеру украсть браузерную задачу, не позволяет потерять исходные доказательства и отделяет повтор
сетевого действия от дедупликации сущностей.

Система сейчас умеет:

- браузерный захват страницы через Camoufox;
- запуск зарегистрированных recon/OSINT-инструментов без shell и произвольных CLI-флагов;
- чтение проверенных региональных API из каталога `config/regional_sources/`;
- admission control, target allow-list, retry, DLQ, дедупликацию и circuit breaker;
- сохранение локальных или S3-совместимых артефактов;
- парковку CAPTCHA/WAF/rate-limit challenge до действия оператора;
- создание `ApprovalRequest`, его явное отклонение либо HMAC-подпись короткоживущего
  одноразового `ApprovalLease`, его отзыв и обязательное worker-side погашение перед выполнением
  возобновлённой задачи;
- публикацию `RawObservationEnvelope` для следующего слоя.

Система сейчас **не** делает следующее:

- не подтверждает юридические полномочия одним полем `tenant_id`;
- не нормализует исходные данные и не создаёт canonical entities;
- не имеет разрешённого secret data plane для CAPTCHA-ответов, cookie, MFA-кодов или паролей;
- не решает CAPTCHA и не перебирает аккаунты, fingerprint или прокси;
- не реализует `SecretRef`, secret broker, подтверждённую human identity и полноценное
  обязательное two-person согласование; self-approval запрещён только на уровне
  token principal, а текущий approval-контур разрешает только capability `challenge.resume`;
- не поддерживает совместимые sticky-сессии с текущим read-only Agentic Proxy Core;
- не исполняет произвольный URL, shell, CLI-флаги, Nuclei template или BBOT-модуль из задания;
- не превращает Axiom, reconFTW и GitDorker в runnable workers;
- не наполняет IVRE автоматически: IVRE здесь только необязательная read-only витрина.

## Нерушимые правила оператора

1. Я запускаю active-инструменты только по документированному разрешению владельца цели.
2. Я заранее задаю `ACTIVE_SCAN_ALLOWED_DOMAINS` и `ACTIVE_SCAN_ALLOWED_CIDRS`. Пустой список —
   нормальный fail-closed режим, а не ошибка настройки.
3. Я не кладу токены, cookie, пароли, CAPTCHA-ответы и proxy credentials в task payload, URL или
   заголовки командной строки.
4. Я не включаю `raw-linux` на обычном приложенческом хосте. Для него нужен выделенный Linux-узел.
5. Я не использую local artifact backend как multi-tenant security boundary.
6. Я не публикую `observation` напрямую как ontology `data`: между ними обязателен projector.
7. Я не изменяю соседний Agentic Proxy Core из этого репозитория.
8. Я не считаю `authorization_scope` доказательством договора: это только хешированный guard scope.

## Быстрый локальный запуск

### Требования

- Docker Engine с Compose v2;
- свободные локальные порты `6379`, `8090` и, для браузерного worker, `8081`;
- реальный Agentic Proxy Core, доступный в общей Docker-сети под именем
  `agentic-proxy-core`, если запускается браузерный или HTTP-proxy worker;
- операторский API token;
- для tool overlay — заранее полученные upstream trees в `tools/` и проверенные образы.

### Подготовка

```bash
cp .env.example .env
openssl rand -hex 32
openssl rand -hex 32
```

Я генерирую **два независимых** значения: первое помещаю в `API_TOKEN` или scoped-конфигурацию
`API_TOKENS`, второе — в `APPROVAL_SIGNING_KEY`. Signing key должен содержать не менее 32 байт и
быть одинаковым у control API и всех worker-ов. Файл `.env` не коммичу.

```dotenv
APPROVAL_SIGNING_KEY=replace-with-a-separate-random-value
APPROVAL_REQUEST_TTL_SECONDS=900
APPROVAL_LEASE_MAX_TTL_SECONDS=900
```

Без signing key approval endpoint-ы закрываются с `503 approval_signing_not_configured`.

Минимальный scoped-набор для раздельных клиентов:

```dotenv
API_TOKENS=submit-token:tasks:write,streams:read,sources:read;request-token:challenges:read,challenges:request-approval,approvals:read;approve-token:approvals:read,approvals:approve;deny-token:approvals:read,approvals:deny;resume-token:challenges:resume,approvals:read;revoke-token:approvals:read,approvals:revoke;ops-token:dlq:read,dlq:requeue,workers:read
```

Разделение requester/approver/denier/resumer/revoker здесь настраивается scopes. Кроме того,
`approve` сравнивает fingerprint token principal с `requested_by` и возвращает
`403 approval_self_approval_forbidden`, если requester пытается сам одобрить request. Это
не равно human identity: один человек всё ещё может владеть двумя токенами. В production я
выдаю неразделяемые токены разным людям через внешний IdP/PAM и проверяю separation of duties
вне этого сервиса.

В командах ниже `CHALLENGE_REQUEST_TOKEN` — token со scopes `challenges:read`,
`challenges:request-approval`, `approvals:read`; `APPROVAL_APPROVE_TOKEN` — approver token;
`APPROVAL_DENY_TOKEN` — denier token; `CHALLENGE_RESUME_TOKEN` — resumer token;
`APPROVAL_REVOKE_TOKEN` — revoker token. Для чтения request/lease я использую подходящий token с
`approvals:read` как `APPROVAL_READ_TOKEN`.

Для active workers сначала заполняю только реально разрешённые цели:

```dotenv
ACTIVE_SCAN_ALLOWED_DOMAINS=lab.example.test,authorized.example
ACTIVE_SCAN_ALLOWED_CIDRS=10.40.0.0/24,2001:db8:40::/48
```

Пересечение диапазонов недостаточно: запрошенная сеть должна целиком находиться внутри allow-list.

### Проверка конфигурации без запуска

```bash
docker compose config --quiet
docker compose -f docker-compose.yml -f docker-compose.tools.yml --profile '*' config --quiet
```

### Запуск control plane

```bash
docker compose up -d --build redis control-api frontier-scheduler
docker compose ps
curl -fsS http://127.0.0.1:8090/healthz
```

`/healthz` проверяет доступность Redis. `/readyz` проверяет Agentic Proxy Core и может честно вернуть
`"ok": false`, если прокси не подключён или не достиг порогов. Это не надо «чинить» подменой
placeholder-контейнера.

### Запуск browser worker

Сначала подключаю реальный Proxy Core. Сервис `agentic-proxy-core` с profile `placeholder` — лишь
заглушка, которая не проксирует трафик.

```bash
docker compose up -d --build camoufox-worker
curl -fsS http://127.0.0.1:8081/health
```

### Запуск regional source worker

Этот pool использует проверенные точные endpoint-ы и не требует готовности Proxy Core:

```bash
docker compose up -d --build regional-source-worker
```

Для `kz_legal_entities_open_data` дополнительно нужен выданный порталом ключ в
`KZ_OPEN_DATA_API_KEY`. Ключ в задание не передаю.

## Как отправить задание

Все защищённые endpoint-ы требуют Bearer token:

```bash
export SCRAPER_API_TOKEN='заменить-на-реальный-токен'
```

Простой браузерный запрос:

```bash
curl --fail-with-body -X POST http://127.0.0.1:8090/tasks \
  -H "Authorization: Bearer ${SCRAPER_API_TOKEN}" \
  -H 'Content-Type: application/json' \
  -d '{
    "target_url": "https://authorized.example/",
    "parser_type": "company_profile",
    "tenant_id": "tenant-a",
    "project_id": "external-surface",
    "campaign_id": "weekly-2026-07",
    "dedupe_key": "tenant-a:authorized.example:weekly-2026-07"
  }'
```

Запрос метаданных CKAN из активного регионального профиля:

```bash
curl --fail-with-body -X POST http://127.0.0.1:8090/tasks \
  -H "Authorization: Bearer ${SCRAPER_API_TOKEN}" \
  -H 'Content-Type: application/json' \
  -d '{
    "target_url": "https://data.gov.kg/api/3/action/package_show",
    "parser_type": "regional_source",
    "tenant_id": "tenant-a",
    "payload": {
      "source_id": "kg_open_data_catalog",
      "query": {"dataset_id": "reviewed-dataset-id"}
    }
  }'
```

`target_url` региональной задачи обязан в точности совпадать с endpoint активного профиля. Лишний
query string, другой path или редирект на непроверенный host будет отклонён. Список профилей:

```bash
curl --fail-with-body \
  -H "Authorization: Bearer ${SCRAPER_API_TOKEN}" \
  'http://127.0.0.1:8090/regional-sources?active_only=true'
```

Полный контракт входов и выходов находится в [INPUTS_OUTPUTS_RU.md](INPUTS_OUTPUTS_RU.md).

## Запуск внешних инструментов

Я подключил каждый инструмент отдельным opt-in profile, чтобы случайный `docker compose up` не
поднимал весь этот зоопарк.

| Profile | Назначение | Тип сети |
| --- | --- | --- |
| `osint-http` | Sherlock, Maigret, Holehe, Ignorant, Toutatis | HTTP proxy |
| `http-recon` | Nuclei, FavFreak | HTTP proxy |
| `heavy-http` | Photon, gowitness, TruffleHog | HTTP proxy, тяжёлые артефакты |
| `partial-http` | BBOT, Amass, SpiderFoot | часть трафика может идти напрямую |
| `active-direct` | Nettacker | module-dependent direct/SOCKS |
| `direct-recon` | ZGrab2 | прямой TCP |
| `ivre` | IVRE query-only | локальная БД |
| `raw-linux` | Masscan, ZMap | raw packets, host network |

Пример запуска безопасного HTTP-пула:

```bash
docker compose -f docker-compose.yml -f docker-compose.tools.yml \
  --profile osint-http up -d --build \
  redis control-api frontier-scheduler sherlock-worker maigret-worker
```

Для Nuclei я сначала монтирую проверенный и закреплённый набор templates в
`config/tools/nuclei-templates/`. Пустая директория или случайно скачанный latest-набор не является
готовой supply chain.

Для Toutatis я указываю операторский файл вне репозитория:

```dotenv
TOUTATIS_SESSION_FILE=/secure/operator-owned/toutatis-session
```

Закоммиченный `REPLACE_ME` преднамеренно не работает.

Masscan/ZMap запускаю только на выделенном Linux-хосте, где уже настроены blocklist/excludefile,
маршрутизация, лимит `MASSCAN_MAX_RATE`/`ZMAP_MAX_RATE` и внешний аварийный останов. Команда profile
сама по себе не является разрешением на сканирование.

## Ежедневная работа оператора

### Перед началом смены

1. Проверяю действительность договора, tenant/project/campaign и target allow-list.
2. Проверяю Redis, object storage, свободное место и retention jobs.
3. Проверяю `/healthz`, `/readyz`, `/workers` и backlog через `/streams`.
4. Проверяю версию images и digest tool images.
5. Проверяю, что raw workers не работают без запланированной кампании.
6. Проверяю срок API/session credentials.

Команды:

```bash
curl -fsS http://127.0.0.1:8090/healthz
curl -fsS http://127.0.0.1:8090/readyz
curl -fsS -H "Authorization: Bearer ${SCRAPER_API_TOKEN}" \
  http://127.0.0.1:8090/streams
curl -fsS -H "Authorization: Bearer ${SCRAPER_API_TOKEN}" \
  http://127.0.0.1:8090/workers
```

### Что я считаю нормальным

- `duplicate=true` при повторной отправке того же `dedupe_key`;
- временное накопление frontier при future priority/deadline;
- retryable failure в `scraper:failed` и отложенная задача в `scraper:retry`;
- припаркованный challenge вместо автоматического обхода;
- `403` для active target вне allow-list;
- `503 api_auth_not_configured`, если я забыл настроить токены;
- `readyz.ok=false`, если обязательный Proxy Core деградировал.

### Что требует реакции

- рост DLQ и malformed stream;
- отсутствие heartbeat активного пула;
- постоянный reclaim pending-задач;
- заполнение artifact volume;
- резкий рост challenge и 429;
- повторяющиеся `TargetAuthorizationError`;
- несоответствие artifact SHA-256;
- появление сырых secrets в логах или артефактах.

## Challenge, CAPTCHA и WAF

Когда adapter поднимает `AccessChallengeRequiredError`, runtime сохраняет ограниченный
restricted-артефакт, атомарно переносит задачу в `scraper:access-challenges` и ACK-ает рабочее
сообщение. Возвращать её в очередь простым boolean больше нельзя: нужен подписанный lease.

Посмотреть ожидающие задачи:

```bash
curl --fail-with-body \
  -H "Authorization: Bearer ${CHALLENGE_REQUEST_TOKEN}" \
  'http://127.0.0.1:8090/access-challenges?count=50'
```

### 1. Создать approval request

После решения challenge во внешней доверенной сессии requester объясняет цель и запрашивает TTL
будущего lease. `purpose` имеет длину 8–1000 символов, `lease_ttl_seconds` — 60–3600 секунд и не
может превышать `APPROVAL_LEASE_MAX_TTL_SECONDS`.

```bash
curl --fail-with-body -X POST \
  -H "Authorization: Bearer ${CHALLENGE_REQUEST_TOKEN}" \
  -H 'Content-Type: application/json' \
  -d '{
    "purpose":"Возобновить одну проверенную оператором задачу",
    "lease_ttl_seconds":300
  }' \
  'http://127.0.0.1:8090/access-challenges/STREAM_MESSAGE_ID/approval-requests'
```

API возвращает `201 OperatorApprovalRequest`. Я сохраняю `request_id`, сверяю `task_id`, tenant,
`target_scope`, `task_digest`, capability `challenge.resume`, purpose и `expires_at`:

```bash
curl --fail-with-body \
  -H "Authorization: Bearer ${APPROVAL_READ_TOKEN}" \
  'http://127.0.0.1:8090/approval-requests/REQUEST_ID'
```

Request живёт не дольше challenge и `APPROVAL_REQUEST_TTL_SECONDS`. Повторная запись того же ID и
повторное решение защищены Redis CAS.

### 2. Одобрить и получить подписанный lease

Approver подтверждает только pending request:

```bash
curl --fail-with-body -X POST \
  -H "Authorization: Bearer ${APPROVAL_APPROVE_TOKEN}" \
  -H 'Content-Type: application/json' \
  -d '{"approved":true}' \
  'http://127.0.0.1:8090/approval-requests/REQUEST_ID/approve'
```

Token principal, записанный в request как `requested_by`, не может сам его одобрить, даже
если тот же token имеет scope `approvals:approve`. API вернёт
`403 approval_self_approval_forbidden` и не создаст lease.

Ответ — HMAC-SHA256 `ApprovalLease` со state `active`, `max_uses=1`, `approval_id`, task/tenant/
challenge bindings, digest, purpose, approver, временем выдачи/истечения и подписью. TTL равен
минимуму из оставшегося времени challenge, запрошенного TTL и operator max TTL.

Проверить lease и его текущее состояние:

```bash
curl --fail-with-body \
  -H "Authorization: Bearer ${APPROVAL_READ_TOKEN}" \
  'http://127.0.0.1:8090/approval-leases/APPROVAL_ID'
```

### 2а. Альтернатива: явно отклонить pending request

Если возобновление нельзя разрешать, denier фиксирует решение с причиной длиной
8–1000 символов:

```bash
curl --fail-with-body -X POST \
  -H "Authorization: Bearer ${APPROVAL_DENY_TOKEN}" \
  -H 'Content-Type: application/json' \
  -d '{"reason":"Оператор не подтвердил право на повторный запуск"}' \
  'http://127.0.0.1:8090/approval-requests/REQUEST_ID/deny'
```

Успех возвращает `200 OperatorApprovalRequest` с `state=denied`, `denied_by`, `denied_at` и
`denial_reason`. Lease не создаётся; после deny попытка approve того же request вернёт `409`.
Решение пишется в audit как `approval.deny`.

### 3. Возобновить ровно тот challenge

```bash
curl --fail-with-body -X POST \
  -H "Authorization: Bearer ${CHALLENGE_RESUME_TOKEN}" \
  -H 'Content-Type: application/json' \
  -d '{"approval_id":"APPROVAL_ID"}' \
  'http://127.0.0.1:8090/access-challenges/STREAM_MESSAGE_ID/resume'
```

Resume заново проверяет подпись, `active` state, expiry, challenge ID, task ID, tenant, target scope
и digest неизменяемого смысла задачи. Затем один Redis script удаляет challenge, добавляет задачу с
несекретным `ApprovalBinding` в parser stream и переводит lease в `bound` с точным новым stream
message ID.

Перед фактическим запуском worker снова проверяет подпись/expiry/bindings и атомарно переводит lease
из `bound` в `consumed`. Lease, привязанный к другой Redis message, отозванный, просроченный или
изменённый, выполнение не разрешает. `attempt` и само поле `approval` исключены из task digest;
target, payload, tenant context, deadline и proxy/session context остаются под хешем.

После consume скрытый retry запрещён: ошибка approval-bound задачи идёт как non-retryable. Для
нового сетевого действия нужен новый challenge и новый lease.

### Отозвать lease

До consume оператор может отозвать `active` или `bound` lease:

```bash
curl --fail-with-body -X POST \
  -H "Authorization: Bearer ${APPROVAL_REVOKE_TOKEN}" \
  -H 'Content-Type: application/json' \
  -d '{"reason":"Оператор отменил разрешение до запуска"}' \
  'http://127.0.0.1:8090/approval-leases/APPROVAL_ID/revoke'
```

Успех возвращает `204`. Уже consumed lease отозвать нельзя: отклонённый transition возвращает
`409`. Только отсутствующий lease возвращает `404`.

Approval API остаётся control plane, а не каналом передачи секрета. Никакие cookie, OTP,
CAPTCHA-token или credentials сюда не вставляю. `SecretRef` пока не реализован. Поэтому наличие
подписанного `ApprovalLease` **не** разрешает подключать автоматический solver, MFA broker, смену
аккаунта или proxy rotation после `403`: для них нужны отдельные capabilities и secret broker.

Старый boolean-only resume больше не поддерживается и отклоняется с `422`.

## Повтор, DLQ и malformed

Получить последние DLQ-записи:

```bash
curl --fail-with-body \
  -H "Authorization: Bearer ${SCRAPER_API_TOKEN}" \
  'http://127.0.0.1:8090/dlq?count=50'
```

Перед requeue я проверяю:

- задача всё ещё разрешена договором;
- endpoint/profile/template не изменился;
- credentials и proxy действительны;
- исходная причина устранена;
- повтор не создаст нежелательный side effect.

```bash
curl --fail-with-body -X POST \
  -H "Authorization: Bearer ${SCRAPER_API_TOKEN}" \
  'http://127.0.0.1:8090/dlq/STREAM_MESSAGE_ID/requeue?reset_attempt=true'
```

Requeue удаляет исходную DLQ-запись и создаёт новое сообщение parser-specific stream. Это не кнопка
«авось прокатит»: бессмысленный массовый requeue быстро создаст тот же DLQ и лишнюю сетевую нагрузку.

Malformed-сообщения не имеют публичного requeue endpoint. Я сначала исправляю producer/contract и
только затем возвращаю данные контролируемым миграционным инструментом.

## Артефакты

Local layout:

```text
ARTIFACT_STORE_PATH/
  <tenant>/<parser_type>/<YYYY-MM-DD>/<task_id>/<success|failure>/
```

S3 layout имеет тот же хвост под `ARTIFACT_S3_PREFIX`. Каждая ссылка содержит URI, media type,
размер, исходный размер, SHA-256, признак truncation и sensitivity.

Правила:

- успешный артефакт больше лимита вызывает failure, а не тихое усечение;
- failure diagnostics могут быть усечены с явным `truncated=true`;
- `failure_report.json` редактирует известные секретные поля;
- consumer обязан проверить SHA-256 после чтения;
- local backend годится для разработки, но не для изоляции tenants;
- в production использую отдельный bucket/prefix policy или изолированные PVC, encryption и
  lifecycle retention.

## Корректная остановка

Для Compose:

```bash
docker compose stop camoufox-worker regional-source-worker frontier-scheduler control-api
docker compose down
```

Redis volume не удаляю, пока не сделана проверенная резервная копия. Команду `down -v` в обычной
эксплуатации не использую.

В Kubernetes сначала запрещаю новые submissions на внешнем gateway, затем масштабирую worker pools
до нуля после завершения in-flight задач. Raw scanner дополнительно останавливаю внешним kill
switch. Scheduler выключаю после worker-ов, иначе он продолжит раздавать due retries.

## Типовые неисправности

### API отвечает `503 api_auth_not_configured`

Не настроен `API_TOKEN`/`API_TOKENS` либо Secret не смонтирован. Анонимного fallback нет и быть не
должно.

### `/healthz` отдаёт 503

Control API не видит Redis. Проверяю `REDIS_URL`, DNS, Secret, NetworkPolicy, TLS/ACL Redis и место на
диске. Не перезапускаю все workers, пока не понял причину.

### `/readyz` возвращает `ok=false`

Проверяю management URL Proxy Core, token и пороги `MIN_PROXY_*`. Regional/direct pool может быть
исправен отдельно, но proxy-required workers не должны брать новые задачи.

### Задачи остаются во frontier

Проверяю `frontier-scheduler`, `SCHEDULER_ENABLED`, deadline и Redis. Затем проверяю наличие worker
с тем же `PARSER_TYPE`; очередь имеет имя `scraper:tasks:<parser_type>`.

### Worker жив, но ничего не получает

Чаще всего неверны `PARSER_TYPE`, consumer group, task stream prefix либо worker ожидает готовый
Proxy Core. Сверяю `/workers`, `/streams` и pod/container environment.

### Active task получает 403

Target не входит в allow-list или извлечённый execution target отличается от того, что я ожидал.
Исправляю scope только после проверки договора. Не расширяю allow-list до `0.0.0.0/0`, чтобы эта
система «просто заработала».

### Артефакт не сохраняется

Проверяю backend, права/PVC, bucket policy, KMS, свободное место и лимит. Для S3 проверяю, что Secret
попал в worker, а не в ConfigMap.

### Слишком много reclaim

Должно выполняться:

```text
lease renew interval < task timeout < pending reclaim idle window
```

Helm chart валидирует это соотношение. Для Compose я проверяю его сам.

## Инцидентный порядок

При подозрении на выход за scope, утечку секрета или нежелательное активное воздействие я:

1. блокирую новые submissions;
2. останавливаю соответствующий worker pool, а для raw scanner применяю сетевой kill switch;
3. отзываю ещё не consumed approval leases, затем API/session/proxy credentials;
4. сохраняю audit, Redis metadata и artifact manifests без распространения самих secrets;
5. фиксирую image digest, task ID, stream IDs, tenant, actor и временной интервал;
6. уведомляю владельца контура по договорному процессу;
7. возобновляю работу только после нового формального разрешения.

## Связанные документы

- [Архитектурные границы](ARCHITECTURE_BOUNDARIES.md)
- [Контракт исходного наблюдения](RAW_OBSERVATION_CONTRACT.md)
- [Каталог входов и выходов](INPUTS_OUTPUTS_RU.md)
- [DevOps и развёртывание](DEVOPS_DEPLOYMENT_RU.md)
- [Паспорта страновых источников](country_targets/README.md)

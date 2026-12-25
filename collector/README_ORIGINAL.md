# Прослойка между парсерами и Proxy Core

Я написал эту прослойку как первый слой сбора: она принимает разрешённые
задачи, проверяет цель и политику, раскладывает работу по очередям, запускает
браузерные, recon- и OSINT-worker-ы и отдаёт исходные наблюдения дальше. Эта прослойка
специально **не превращает** исходные данные в людей, компании или связи — это работа
следующего entity-extraction слоя.

Актуальный план доработки: [`TODO_RU.md`](TODO_RU.md). Оглавление всей документации:
[`docs/README.md`](docs/README.md).

## Границы, которые я не размазываю

- Этот репозиторий — изменяемая orchestration-прослойка.
- Agentic Proxy Core — внешняя **read-only** зависимость. Я не правлю его исходники из этого репо.
- `tools/` — зафиксированные upstream-деревья. Я монтирую их read-only, а адаптеры пишу в `src/`.
- Слой извлечения сущностей владеет нормализацией, entity resolution, confidence и merge.
- Наличие парсера не является разрешением на сбор. Active-цели по умолчанию запрещены.

Подробно: [`docs/ARCHITECTURE_BOUNDARIES.md`](docs/ARCHITECTURE_BOUNDARIES.md).

## Как эта поебота едет

```text
POST /tasks
  -> аутентификация + parser policy + target allow-list + admission
  -> scraper:frontier
  -> frontier scheduler
  -> scraper:tasks:<parser_type>
  -> worker
       -> payload + observation -> scraped:validated
       -> retryable failure     -> scraper:retry
       -> terminal failure      -> scraper:dlq
       -> malformed task        -> scraper:malformed
       -> CAPTCHA/WAF/MFA gate  -> scraper:access-challenges
```

Успешный worker атомарно пишет в Redis два поля:

- `payload` — legacy `ScrapedRecord`;
- `observation` — versioned `RawObservationEnvelope` для следующего слоя.

Я сохраняю source-native ключи и значения, provenance, tenant/project context,
версию инструмента, sensitivity, retention и хеши артефактов. Контракт описан в
[`docs/RAW_OBSERVATION_CONTRACT.md`](docs/RAW_OBSERVATION_CONTRACT.md).

## Что уже работает

- parser-specific Redis Streams и consumer groups;
- priority frontier, dedupe, deadline, retry, DLQ и quarantine;
- heartbeat, reclaim pending messages, hard timeout и worker lease refresh;
- readiness gate Proxy Core, circuit breaker, rate limit и backpressure;
- exact target authorization для active tools;
- shell-free argv builders и ограниченный subprocess runner;
- ограниченные артефакты с SHA-256, local/S3 backend и redaction;
- каталог региональных источников для AF, AM, AZ, BY, GE, IR, KG, KZ, MD, TJ, UA и UZ;
- parking для CAPTCHA/WAF/rate-limit challenge;
- `OperatorApprovalRequest` и HMAC-подписанный одноразовый `ApprovalLease`;
- явный deny и технический запрет requester-у одобрять собственный request;
- атомарная привязка lease к task digest и Redis message;
- worker-side claim/consume перед запуском, TTL, revoke и audit;
- scoped bearer tokens, metrics и OpenTelemetry hooks;
- Compose, Kubernetes и Helm манифесты.

## Чего ещё нет

Я не прикидываюсь, что backlog — это готовый production. Пока нет tenant membership/OIDC,
привязки token principal к человеку и полного two-person approval, `SecretRef`/secret broker,
CAPTCHA-provider adapter-ов, account/profile/proxy pools,
MFA broker, sandbox для произвольного DSL, distributed kill switch и KMS-подписи. Всё это разложено
по зависимостям в [`TODO_RU.md`](TODO_RU.md).

## Быстрый запуск

Нужны Docker Compose, реальный read-only Proxy Core в той же Docker-сети и Python 3.11+
для локальных тестов.

```bash
cp .env.example .env
openssl rand -hex 32
```

Результат `openssl` записываю в `API_TOKEN`, а для `APPROVAL_SIGNING_KEY` генерирую отдельный
секрет не короче 32 байт. Без API token защищённые route-ы отвечают `503`; без approval key
весь approval flow тоже fail-closed.

```bash
docker compose up --build redis control-api frontier-scheduler regional-source-worker
```

Для browser worker-а:

```bash
docker compose up --build redis control-api frontier-scheduler camoufox-worker
```

Перед active-сбором я заполняю только договором разрешённые scope:

```dotenv
ACTIVE_SCAN_ALLOWED_DOMAINS=lab.example.test,authorized.example
ACTIVE_SCAN_ALLOWED_CIDRS=10.40.0.0/24,2001:db8:40::/48
```

Пустой allow-list запрещает все active-задачи. Это не баг, а та самая защитная поебота,
которая не даёт случайно улететь сканом в чужую сеть.

## Подача задачи

```bash
curl -X POST http://127.0.0.1:8090/tasks \
  -H 'Authorization: Bearer REPLACE_WITH_API_TOKEN' \
  -H 'Content-Type: application/json' \
  -d '{"target_url":"https://example.com","parser_type":"company_profile"}'
```

Каждый runnable parser слушает свою очередь `scraper:tasks:<parser_type>`. Добавить новый parser —
значит добавить типизированный adapter, регистрацию, policy gates, отдельный pool и тесты. Я не
принимаю произвольные CLI-флаги из задачи.

## Operator approval для challenge

Когда worker видит CAPTCHA/WAF/интерактивный barrier, он не ломится напролом. Он сохраняет
ограниченное evidence, паркует задачу и ждёт оператора.

1. Оператор создаёт request:

```http
POST /access-challenges/{message_id}/approval-requests
{"purpose":"Возобновить одну проверенную задачу","lease_ttl_seconds":300}
```

2. Другой token principal со scope `approvals:approve` выдаёт lease; principal,
   создавший request через `challenges:request-approval`, не может одобрить собственный request:

```http
POST /approval-requests/{request_id}/approve
{"approved":true}
```

Если запуск не разрешён, operator фиксирует отказ без выдачи lease:

```http
POST /approval-requests/{request_id}/deny
{"reason":"Оператор отклонил этот запуск"}
```

Для deny нужен отдельный scope `approvals:deny`. Сравнение requester/approver выполняется по
необратимому fingerprint bearer-токена. Это защищает от self-approval одним token principal, но
не доказывает, что двумя разными токенами владеют два разных человека, и не является полноценным
two-person approval.

3. Resumer передаёт только несекретный ID:

```http
POST /access-challenges/{message_id}/resume
{"approval_id":"..."}
```

Lease привязан к `task_id`, tenant, target scope, canonical task digest, точному challenge и TTL. Redis
атомарно переводит его `active -> bound`, а worker перед run — `bound -> consumed`. Повторный
автоматический retry такой задачи запрещён. До resume lease можно отозвать:

```http
POST /approval-leases/{approval_id}/revoke
{"reason":"Оператор отменил этот запуск"}
```

Старый boolean `authorized_session_confirmed=true` удалён. Выделенных полей для cookie, CAPTCHA answer
и OTP в API нет, а любые незаявленные поля получают `422`. Но `purpose` и `reason` пока остаются
обычным текстом без content-DLP, поэтому вставлять туда секреты запрещено эксплуатационным регламентом.
Точный threat model и ограничения — в
[`docs/SECURITY_CONTROL_PLANE_RU.md`](docs/SECURITY_CONTROL_PLANE_RU.md).

## Инструменты

| Parser | Инструмент | Режим |
|---|---|---|
| `sherlock_lookup`, `maigret_lookup` | Sherlock, Maigret | OSINT HTTP/SOCKS |
| `spiderfoot_scan`, `bbot_scan` | SpiderFoot, BBOT | модульный, active allow-list |
| `nuclei_scan`, `nettacker_scan` | Nuclei, Nettacker | active allow-list |
| `amass_enum` | OWASP Amass v5 | HTTP best-effort, DNS direct |
| `masscan_scan`, `zmap_scan` | Masscan, ZMap | raw packets, отдельный Linux node |
| `zgrab2_grab` | ZGrab2 | direct TCP по discovered service |
| `ivre_query` | IVRE | только read-only запрос к готовой БД |
| `holehe_email_lookup`, `ignorant_phone_lookup` | Holehe, Ignorant | privacy-sensitive, default deny |
| `toutatis_instagram_lookup` | Toutatis | session только из mounted secret file |
| `favfreak_favicon_scan`, `photon_crawl`, `gowitness_capture` | FavFreak, Photon, gowitness | bounded HTTP/browser |
| `trufflehog_repository_scan` | TruffleHog | HTTP Git, verification egress off |

Axiom, reconFTW и GitDorker остаются source-only quarantine: я их не регистрирую и не запускаю.
IVRE — опциональная query-only проекция, а не скрытый слой нормализации.

Внешние worker-ы подключаю как Compose overlay:

```bash
docker compose -f docker-compose.yml -f docker-compose.tools.yml --profile '*' config --quiet
docker compose -f docker-compose.yml -f docker-compose.tools.yml \
  --profile osint-http up --build redis control-api frontier-scheduler \
  sherlock-worker maigret-worker
```

`raw-linux` даёт Masscan/ZMap `NET_RAW`, `NET_ADMIN` и host networking. Я запускаю эту хрень только
на отдельном Linux-узле и только по CIDR из договора.

## Региональные источники

`config/regional_sources/` содержит проверенные source profile-и. Источник становится executable
только при точном HTTPS endpoint, method, query allow-list, response limit, access contract и свежем
доказательстве проверки. Homepage — не API. Паспорта стран лежат в
[`docs/country_targets/`](docs/country_targets/README.md), а решения build/adopt — в
[`docs/TOOL_EVALUATION_CIS_ME.md`](docs/TOOL_EVALUATION_CIS_ME.md).

## Control API

Без аутентификации доступны только probes/metrics. OpenAPI UI отключён.

- `GET /healthz`, `GET /readyz`, `GET /metrics`;
- `POST /tasks`, `GET /streams`, `GET /workers`;
- `GET /dlq`, `POST /dlq/{message_id}/requeue`;
- `GET /regional-sources`;
- `GET /access-challenges`;
- `POST /access-challenges/{message_id}/approval-requests`;
- `GET /approval-requests/{request_id}`;
- `POST /approval-requests/{request_id}/approve`;
- `POST /approval-requests/{request_id}/deny`;
- `GET /approval-leases/{approval_id}`;
- `POST /approval-leases/{approval_id}/revoke`;
- `POST /access-challenges/{message_id}/resume`.

Approval route-ы разделены scope-ами: `challenges:request-approval`, `approvals:read`,
`approvals:approve`, `approvals:deny`, `approvals:revoke` и `challenges:resume`. Request, grant,
явный deny, resume, revoke и worker consume пишутся в audit как `approval.request`,
`approval.grant`, `approval.deny`, `access_challenge.resume`, `approval.revoke` и
`approval.consume`; запрещённая попытка self-approval тоже оставляет rejected `approval.grant`.

Точные scope, тела, ответы, Redis keys и output-контракты собраны в
[`docs/INPUTS_OUTPUTS_RU.md`](docs/INPUTS_OUTPUTS_RU.md).

## Тесты

```bash
python -m pytest -m "not integration"
docker compose -f docker-compose.test.yml up -d redis-test
INTEGRATION_REDIS_URL=redis://localhost:6380/15 python -m pytest -m integration
docker compose -f docker-compose.test.yml down
```

Проверка Compose без запуска:

```bash
docker compose -f docker-compose.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.tools.yml --profile '*' config --quiet
docker compose -f docker-compose.test.yml config --quiet
```

## Деплой

Для production я использую Helm chart из `deploy/helm/scraper-orchestration/`, секрет с
`approval-signing-key`, отдельные worker pool-ы и node isolation для raw-инструментов.

```bash
helm upgrade --install scraper ./deploy/helm/scraper-orchestration \
  --namespace scraper-orchestration \
  --create-namespace
```

Полная инструкция эксплуатации: [`docs/OPERATIONS_RU.md`](docs/OPERATIONS_RU.md). Compose, Kubernetes,
Helm, secrets, CI/CD, upgrade и rollback: [`docs/DEVOPS_DEPLOYMENT_RU.md`](docs/DEVOPS_DEPLOYMENT_RU.md).

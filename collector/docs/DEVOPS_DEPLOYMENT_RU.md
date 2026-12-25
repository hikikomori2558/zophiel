# DevOps и развёртывание

Статус документа: практическая инструкция для текущих Docker Compose, reference Kubernetes
manifests и Helm chart. Production-путь — Helm chart
`deploy/helm/scraper-orchestration`; файлы `deploy/k8s/` я держу как читаемые reference-примеры, а
не как полностью готовую платформу.

## Цель развёртывания

Я разделяю систему на control plane и изолированные execution pools:

```text
                    +-------------------+
клиент -> gateway ->| control-api       |
                    +---------+---------+
                              |
                       Redis Streams/ZSET
                              |
           +------------------+------------------+
           |                  |                  |
       scheduler       browser/http pools   direct/raw pools
           |                  |                  |
           +------------------+------------------+
                              |
                  S3/PVC immutable artifacts
```

Agentic Proxy Core разворачивается отдельно и остаётся read-only dependency. Entity-extraction
layer также отдельный deployment и не импортируется в worker images.

Эта хрень специально раздроблена на pools. Один универсальный privileged pod с браузером,
Masscan, cloud credentials и всеми секретами был бы удобнее ровно до первого инцидента.

## Поддерживаемые способы запуска

| Способ | Назначение | Статус |
| --- | --- | --- |
| Python `.venv` | разработка и unit tests | поддерживается |
| `docker-compose.yml` | локальный control plane, browser и regional worker | поддерживается |
| `docker-compose.tools.yml` | opt-in tool pools | поддерживается, требует `tools/` |
| `deploy/k8s/*.yaml` | читаемый reference | не полный production bundle |
| Helm chart | production packaging | предпочтительный путь |

## Зависимости production

- Kubernetes с Pod Security и NetworkPolicy enforcement;
- Helm 3;
- внешний Redis 7 с persistence, ACL/TLS и резервным копированием;
- KEDA, если включён autoscaling;
- registry с immutable image digests;
- S3-совместимое object storage или изолированные PVC;
- внешний Secret Manager/External Secrets/CSI driver;
- единый `APPROVAL_SIGNING_KEY` для control API и всех worker pools;
- отдельный Agentic Proxy Core для proxy-required pools;
- OTLP collector и Prometheus scrape, если включена наблюдаемость;
- выделенные Linux nodes для `raw-privileged`;
- ingress/API gateway с TLS, IP policy и дополнительным audit.

Helm chart Redis не устанавливает. Это осознанно: очередь и журнал выполнения не должны зависеть от
жизненного цикла приложения.

## Сборка и проверка

### Python

```bash
python3.12 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install '.[dev]'
.venv/bin/ruff check .
.venv/bin/pytest -m 'not integration'
```

Integration tests:

```bash
docker compose -f docker-compose.test.yml up -d redis-test
INTEGRATION_REDIS_URL=redis://127.0.0.1:6380/15 .venv/bin/pytest -m integration
docker compose -f docker-compose.test.yml down
```

### Базовые images

```bash
docker build -f docker/camoufox-worker.Dockerfile \
  -t registry.example/scraper-orchestration-layer:VERSION .
docker build -f docker/regional-worker.Dockerfile \
  -t registry.example/scraper-orchestration-regional:VERSION .
```

Каждый внешний tool имеет отдельный Dockerfile в `docker/tools/`. Контекст сборки — корень
репозитория; upstream tree читается из `tools/<name>` и не изменяется адаптером.

Перед публикацией я выполняю:

```bash
docker compose config --quiet
docker compose -f docker-compose.yml -f docker-compose.tools.yml \
  --profile '*' config --quiet
helm lint deploy/helm/scraper-orchestration
helm template scraper deploy/helm/scraper-orchestration >/tmp/scraper-rendered.yaml
```

В CI уже запускаются Ruff, весь pytest с Redis, Compose config, Helm lint, базовая Docker build и
Trivy filesystem scan для HIGH/CRITICAL. Для production pipeline я дополнительно требую:

- SBOM для каждого image;
- vulnerability scan именно image, а не только filesystem;
- подпись image и проверку admission controller-ом;
- immutable digest promotion между окружениями;
- проверку лицензий pinned upstream tools;
- подпись/ревью Nuclei templates;
- `helm template` + policy-as-code + server-side dry-run.

Эти дополнительные gates пока не реализованы в репозитории, поэтому не считаю их магически
существующими.

## Images и версии

В production не использую `latest`. В values задаю digest:

```yaml
image:
  repository: registry.example/scraper-orchestration-layer
  tag: "2026.07.15"
  pullPolicy: IfNotPresent

workerPools:
  - name: company-profile
    parserType: company_profile
    executionClass: heavy
    image:
      repository: registry.example/scraper-orchestration-layer
      digest: sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
```

Когда pool использует digest, chart передаёт его как `TOOL_IMAGE_DIGEST`; он попадает в provenance
наблюдения. Digest upstream source хранится отдельно в `tools/tools.lock.json`.

## Секреты

В Git не храню реальные значения. `deploy/k8s/secret.example.yaml` — только форма ключей, а
`change-me` и `replace-with-...` не являются допустимыми значениями.

Минимальные keys:

- `redis-url`;
- `api-token` или `api-tokens`;
- `approval-signing-key` — отдельный случайный секрет не короче 32 байт;
- provider-specific API keys, например `kz-open-data-api-key`;
- отдельные session secret files, если конкретный worker это поддерживает;
- S3 credentials, если не используется workload identity.

Для разовой лаборатории Secret можно создать без сохранения YAML:

```bash
kubectl -n scraper-orchestration create secret generic scraper-orchestration-secrets \
  --from-literal=redis-url='redis://user:password@redis.example:6379/0' \
  --from-literal=api-token='REPLACE_WITH_RANDOM_VALUE' \
  --from-literal=approval-signing-key='REPLACE_WITH_SEPARATE_RANDOM_32_BYTE_VALUE'
```

Команда может попасть в shell history и process listing. В production использую External Secrets,
Vault/CSI или GitOps с шифрованием. API/session secret ротирую независимо от image release.

Для production вместо общего admin `API_TOKEN` задаю несколько значений в `API_TOKENS` и разделяю
минимальные approval-права, например:

```dotenv
API_TOKENS=requester-secret:challenges:read,challenges:request-approval;approver-secret:approvals:read,approvals:approve;denier-secret:approvals:read,approvals:deny;resumer-secret:challenges:resume;revoker-secret:approvals:revoke
```

Значения bearer-токенов должны быть независимыми секретами. API хранит в request только их
необратимые fingerprints и запрещает approve, если fingerprint approver совпал с requester.
Это token-principal separation: оно не устанавливает человеческую личность владельца токена и не
даёт полноценной гарантии two-person approval. Scope `approvals:deny` нужен именно для
`POST /approval-requests/{request_id}/deny`; deny атомарно завершает pending request без lease.

`APPROVAL_SIGNING_KEY` подписывает immutable grant fields через HMAC-SHA256. Он не является API
token и не должен совпадать с ним. Helm монтирует один и тот же key в control API и каждый worker:
API выдаёт/проверяет lease, worker перед запуском независимо проверяет и погашает его.

Текущая реализация не имеет key ID или key ring. Поэтому обычная rolling rotation signing key
сломает ещё живые leases на pods со старым ключом. Для ротации я:

1. запрещаю создание новых approval requests;
2. отзываю active/bound leases, которые ещё можно отозвать;
3. жду истечения максимального `APPROVAL_LEASE_MAX_TTL_SECONDS` и проверяю отсутствие approval-bound
   задач в очередях;
4. обновляю Secret и API/worker deployments как согласованную операцию;
5. только после полной готовности всех pods снова открываю approval endpoints.

`SecretRef`/secret broker пока не реализован; signing key нельзя использовать как замену каналу
передачи cookie, OTP или CAPTCHA token.

Для file-based session:

```yaml
secretFiles:
  - secretName: toutatis-session
    key: sessionid
    fileName: sessionid
    mountPath: /run/secrets/toutatis
    envName: TOUTATIS_SESSION_FILE
```

Chart запрещает секретному параметру переопределять зарезервированные runtime variables. Эта
занудная поебота защищает `REDIS_URL`, `PARSER_TYPE`, proxy policy, `PATH` и sandbox paths от
случайного или злого Secret.

## Локальный Compose

### Control plane

```bash
cp .env.example .env
docker compose up -d --build redis control-api frontier-scheduler
docker compose ps
docker compose logs --tail=100 control-api frontier-scheduler
```

Docker публикует API на `127.0.0.1:8090` по умолчанию. Изменение
`CONTROL_API_BIND_ADDRESS=0.0.0.0` открывает порт наружу и требует внешнего TLS gateway/firewall;
Bearer token сам по себе не заменяет transport security.

Для approval-контура в `.env` задаю:

```dotenv
APPROVAL_SIGNING_KEY=replace-with-at-least-32-random-bytes
APPROVAL_REQUEST_TTL_SECONDS=900
APPROVAL_LEASE_MAX_TTL_SECONDS=900
```

Base Compose передаёт `.env` control API, Camoufox и regional worker-у. Перед запуском любого
дополнительного pool я проверяю внутри контейнера наличие **того же** signing key, не печатая его
значение. Если worker key не получил, approval-bound задача fail closed с
`ApprovalLeaseInvalidError`.

### Browser worker

```bash
docker compose up -d --build camoufox-worker
```

Он требует реальный Proxy Core. Profile `placeholder` содержит Alpine с бесконечным sleep и нужен
только как напоминание о внешней зависимости.

### Tool overlay

```bash
docker compose -f docker-compose.yml -f docker-compose.tools.yml \
  --profile http-recon up -d --build \
  redis control-api frontier-scheduler nuclei-worker favfreak-worker
```

Общий шаблон tool worker включает read-only root, `cap_drop: ALL`, `no-new-privileges`, bounded
tmpfs, PID/CPU/memory limits и отдельные state/output volumes.

`raw-linux` — исключение: host networking, root и только `NET_RAW`/`NET_ADMIN`. Его запускаю на
выделенном Linux-хосте. Docker Desktop/macOS не является корректной production-платформой для raw
scanner.

### Состояние Compose

Volumes:

- `redis-data` — AOF Redis;
- `scraper-artifacts` — local artifacts;
- `minio-data` — лабораторный MinIO;
- `<tool>-output` и `<tool>-state` — bounded tool state/output.

`minio` использует тестовые credentials `minioadmin/minioadmin` и profile `minio`. В таком виде
его нельзя выставлять наружу или называть production object storage.

## Развёртывание Helm

### 1. Namespace и зависимости

```bash
kubectl create namespace scraper-orchestration
kubectl get crd scaledobjects.keda.sh
```

Если KEDA не установлена, выключаю `autoscaling.enabled` у scheduler и всех pools либо устанавливаю
KEDA до release.

### 2. Production values

Создаю отдельный `values-prod.yaml`, не редактируя базовый `values.yaml` под окружение:

```yaml
image:
  repository: registry.example/scraper-orchestration-layer
  tag: "2026.07.15"
  pullPolicy: IfNotPresent

redis:
  urlSecretName: scraper-orchestration-secrets
  urlSecretKey: redis-url
  address: redis.example:6379
  streams:
    outputMode: streams

approval:
  signingSecretName: scraper-orchestration-secrets
  signingSecretKey: approval-signing-key
  requestTtlSeconds: 900
  leaseMaxTtlSeconds: 900

proxy:
  browserUrl: http://agentic-proxy-core.proxy-system.svc:8080
  managementUrl: http://agentic-proxy-core.proxy-system.svc:8081

workerDefaults:
  artifactStoreBackend: s3
  artifactS3Bucket: restricted-scraper-artifacts
  artifactS3Region: eu-central-1
  artifactS3Prefix: production
  artifactS3ServerSideEncryption: aws:kms
  artifactS3SseKmsKeyId: alias/scraper-artifacts

workerPools:
  - name: regional-source
    parserType: regional_source
    executionClass: micro
    image:
      repository: registry.example/scraper-orchestration-regional
      tag: "2026.07.15"
    proxy:
      mode: none
    concurrency: 4
    taskTimeoutSeconds: 90
    pendingReclaimMinIdleMs: 180000
    taskLeaseRenewIntervalSeconds: 30
    replicas: 1
    autoscaling:
      enabled: true
      minReplicas: 0
      maxReplicas: 12
      pendingEntriesCount: "20"
```

Готовые формы находятся в `deploy/helm/scraper-orchestration/examples/values-*.yaml`.
`values-meta.yaml` — намеренно нерабочая форма будущего controller, а не готовый Axiom deployment.

### 3. Валидация

```bash
helm lint deploy/helm/scraper-orchestration -f values-prod.yaml
helm template scraper deploy/helm/scraper-orchestration \
  -n scraper-orchestration -f values-prod.yaml >/tmp/scraper-rendered.yaml
kubectl apply --server-side --dry-run=server -f /tmp/scraper-rendered.yaml
```

Chart проверяет среди прочего:

- read-only root filesystem;
- `allowPrivilegeEscalation=false` и `privileged=false`;
- drop всех capabilities;
- non-root для обычных classes;
- специальное подтверждение `rawPrivilegeAcknowledged=true`;
- запрет hostNetwork вне `raw-privileged`;
- допустимый proxy mode;
- наличие service account при automount token;
- диапазон 60–3600 секунд для request/lease TTL и обязательную ссылку на signing Secret;
- соотношение lease/timeout/reclaim;
- конфликты secret env и mount paths.

### 4. Install/upgrade

```bash
helm upgrade --install scraper deploy/helm/scraper-orchestration \
  --namespace scraper-orchestration \
  -f values-prod.yaml \
  --atomic \
  --timeout 10m
```

Проверка:

```bash
kubectl -n scraper-orchestration get deploy,pod,svc,scaledobject
kubectl -n scraper-orchestration rollout status deploy/scraper-scraper-orchestration-api
kubectl -n scraper-orchestration logs deploy/scraper-scraper-orchestration-api --tail=100
```

Фактическое имя зависит от Helm release/chart fullname; сначала смотрю `kubectl get deploy`.

## Execution classes

| Class | Для чего | Привилегии | Workspace по умолчанию |
| --- | --- | --- | --- |
| `micro` | короткие API/OSINT задачи | non-root, без capabilities | малый |
| `heavy` | browser, screenshots, crawl, repo scan | non-root, без capabilities | большой |
| `meta` | будущие durable controllers | non-root, без capabilities | persistent state возможно |
| `raw-privileged` | Masscan/ZMap | root, `NET_RAW`, `NET_ADMIN`, optional hostNetwork | отдельный |

Pool не может подменить security context произвольным фрагментом values. Он может выбрать class,
ресурсы и bounded workspace. Это убирает целый класс «ну я тут добавил privileged, потому что иначе
не ехало».

## Сеть

### Proxy-required pools

HTTP pools получают только `TOOL_HTTP_PROXY_URL`; стандартные `HTTP_PROXY/HTTPS_PROXY` включаются
отдельным `injectStandardEnv`. SOCKS URL задаётся явно. Masscan и ZMap proxy variables не получают.

### NetworkPolicy

Reference `deploy/k8s/networkpolicy.yaml` разрешает всем pods только Redis/Proxy management внутри
cluster и DNS наружу. Он **не** разрешает прямой внешний TCP/443. Это хороший fail-closed baseline
для proxy-only pools, но regional direct workers с ним не смогут обратиться к государственным API.

В production я не расширяю policy одним `0.0.0.0/0:443`. Я создаю отдельные policies по labels
pool-а и разрешаю:

- Redis endpoint;
- Proxy Core для proxy-required pools;
- DNS resolver;
- OTLP/object storage endpoints;
- точные egress destinations регионального профиля;
- для raw pool — только утверждённые CIDR и отдельный node/network segment.

Стандартный Kubernetes NetworkPolicy плохо выражает DNS-name allow-list. Для динамических адресов
использую egress gateway/CNI с FQDN policy и фиксирую фактический egress в audit.

Helm chart сам NetworkPolicy сейчас не создаёт. Её нужно поставлять отдельным platform bundle. Это
важный operational gap, а не скрытая функция chart-а.

## Хранилище артефактов

### Local/PVC

Local backend подходит для dev и single-node. В Helm каждый pool без PVC получает `emptyDir`, то
есть артефакты исчезнут при пересоздании pod. Для production задаю
`artifactPersistentVolumeClaim` или S3 backend.

PVC разделяю по tenant/security domain либо ставлю над ним отдельный авторизующий слой. Сам путь
`<tenant>/...` не является контролем доступа.

### S3

Обязательные настройки:

- private bucket;
- блок public access;
- TLS endpoint;
- workload identity или Secret;
- server-side encryption, желательно KMS;
- lifecycle по retention policy;
- versioning/object lock, если требует аудит;
- bucket policy с prefix/tenant isolation;
- отдельный backup/inventory процесс.

Worker записывает `s3://...` URI и SHA-256. Наличие объекта проверяет downstream consumer; URI без
проверки хеша не считается доказательством целостности.

## Redis

Система использует Redis Streams, sorted sets, sets и TTL keys. Требования:

- persistence AOF/RDB согласно RPO;
- replica/failover согласно RTO;
- ACL для приложения;
- TLS или изолированный trusted network;
- memory policy, которая не выбрасывает рабочие streams незаметно;
- мониторинг memory, fragmentation, latency, stream length, pending entries и AOF health;
- резервное копирование до destructive maintenance.

Глобальный `REDIS_STREAM_MAXLEN` пуст по умолчанию. Отдельные DLQ/failed/audit/malformed/challenge
лимиты есть в `Settings`, но Compose явно задаёт только часть. Перед production я рассчитываю
retention и проверяю, какие значения реально попали в pod environment.

Redis outage считается transient: workers переподключаются с exponential backoff. Это не отменяет
наблюдение за pending tasks и повторную проверку outputs после восстановления.

## Probes и готовность

| Компонент | Endpoint/probe | Что реально проверяет |
| --- | --- | --- |
| Control API | `/healthz` | Redis доступен |
| Control API | `/readyz` | Proxy Core и пороги proxy pool |
| Control API | `/metrics` | Prometheus exposition |
| Worker | `/health` на `8081` | poison-pill health state |
| Scheduler | exec Redis `PING` в Helm | Redis доступен |

Текущий Helm Deployment API использует `/healthz` и для readiness, а не `/readyz`. Поэтому
Kubernetes может считать API ready при недоступном Proxy Core. Я ставлю `/readyz` в отдельный
external readiness/SLO monitor и не воспринимаю pod Ready как готовность browser pipeline.

Reference `deploy/k8s` местами имеет более слабые defaults, например writable root у старых
control/browser manifests. Helm chart содержит более строгую validation; поэтому production идёт
через Helm.

## Наблюдаемость

### Prometheus

`GET /metrics` не требует API token и должен быть доступен только monitoring network. Основные
метрики:

- `scraper_tasks_consumed_total`;
- `scraper_tasks_succeeded_total`;
- `scraper_tasks_failed_total`;
- `scraper_tasks_retried_total`;
- `scraper_tasks_dlq_total`;
- `scraper_tasks_deduped_total`;
- `scraper_tasks_reclaimed_total`;
- `scraper_task_duration_seconds`;
- `scraper_worker_status`;
- `scraper_redis_stream_length`;
- `scraper_proxy_core_ready`;
- `scraper_proxy_core_connect_capable`.

Замечание: Prometheus registry находится в каждом процессе. API `/metrics` не агрегирует метрики
worker pods автоматически. Каждый exporter/process нужно scrape-ить там, где endpoint реально
экспортируется; у worker health server сейчас есть только `/health`. Для полноценных worker metrics
нужен отдельный exporter/endpoint — это текущий gap.

### OpenTelemetry

```yaml
otel:
  enabled: true
  serviceName: scraper-orchestration-layer
  exporterOtlpEndpoint: http://otel-collector.observability.svc:4317
```

Entry points добавляют suffix `-api`, `-scheduler` или `-worker`. Collector должен редактировать
чувствительные атрибуты; raw payload и credentials в spans не отправляю.

### Логи и audit

Application logs структурированы и уходят в stdout. Control actions дополнительно пишутся в
`scraper:audit`. Audit stream необходимо экспортировать в неизменяемое долговременное хранилище:
Redis maxlen не является WORM-журналом.

В approval-контуре экспортирую `approval.request`, accepted/rejected `approval.grant`,
`approval.deny`, `access_challenge.resume`, `approval.revoke` и `approval.consume`. Для deny
проверяю actor fingerprint, reason, request/tenant/target scope и task digest; для запрещённого
self-approval — rejected `approval.grant` с reason `approval_self_approval_forbidden`. Эти записи
доказывают действия token principals, но без внешнего IdP не доказывают участие разных людей.

## Автомасштабирование

KEDA смотрит на parser-specific stream `scraper:tasks:<parserType>`. Pools не делят очередь разных
парсеров.

При настройке учитываю:

- внешний rate limit и договорный бюджет важнее backlog;
- `replicas * concurrency` не должен превышать source/account/proxy quota;
- тяжёлые pools обычно имеют `concurrency: 1`;
- regional profile дополнительно имеет Redis token bucket на source;
- raw scanners не масштабируются автоматически;
- scheduler не должен быть единственной точкой без restart policy.

Масштабирование до нуля допустимо только когда KEDA и consumer group корректно видят новые записи.

## Rolling upgrade

Порядок:

1. Проверяю совместимость `ScrapeTask`, `ApprovalBinding`, `ApprovalLease` и
   `RawObservationEnvelope` schema version.
2. Не меняю `APPROVAL_SIGNING_KEY` в обычном application rollout; его rotation — отдельная
   согласованная процедура выше.
3. Разворачиваю control API, совместимый со старым и новым worker.
4. Обновляю scheduler.
5. Обновляю один worker pool canary-репликой.
6. Проверяю success, DLQ, artifact hashes, challenge, approval states/audit и downstream projector
   quarantine.
7. Обновляю остальные pools по одному execution class.
8. Только после этого удаляю поддержку старого контракта.

Worker ACK-ает задачу после публикации результата. При рестарте возможен reclaim и повторное
выполнение; result dedupe снижает дубли, но side-effecting parsers в систему добавлять без
idempotency нельзя.

## Rollback

```bash
helm -n scraper-orchestration history scraper
helm -n scraper-orchestration rollback scraper REVISION --wait --timeout 10m
```

Rollback image не откатывает данные Redis/S3. Перед несовместимой миграцией контракта нужен
отдельный план и backup. Удаление Helm release не должно удалять внешний Redis, bucket или PVC с
аудитом.

## Резервное копирование и восстановление

Минимальный backup set:

- Redis AOF/RDB и ACL/config metadata;
- S3 bucket/PVC artifacts;
- audit export;
- Helm values без секретов;
- Secret Manager versions/recovery metadata;
- metadata текущей approval key version и TTL policy без раскрытия самого signing key;
- image digests, SBOM, tool lock и Nuclei template revision;
- regional source catalog revision.

Проверка restore проводится отдельно от production. После восстановления я сопоставляю stream IDs,
pending groups, artifact SHA-256 и downstream offsets. Слепое восстановление Redis поверх живого
кластера может повторно запустить старые active задачи.

## Удаление окружения

```bash
helm -n scraper-orchestration uninstall scraper
```

Затем отдельно, по retention/incident policy, удаляются PVC, Redis database и object storage.
Автоматически удалять доказательства вместе с release нельзя.

Для локальной лаборатории:

```bash
docker compose down
```

`docker compose down -v` уничтожает Redis и локальные артефакты. Я использую его только когда это
явно разрешённая очистка одноразового стенда.

## Production checklist

- [ ] image tags заменены на digests;
- [ ] API доступен только через TLS gateway и scoped tokens;
- [ ] Redis внешний, persistent, с ACL/TLS/backup;
- [ ] Proxy Core реальный, а placeholder не запущен;
- [ ] object storage/PVC durable и encrypted;
- [ ] Secret Manager используется вместо values/plain YAML;
- [ ] `approval-signing-key` не короче 32 байт, отличается от API token и одинаков у API/worker-ов;
- [ ] request/lease TTL ограничены 60–3600 секундами, approval scopes выданы по least privilege,
      requester и approver используют разные token principals, а deny требует `approvals:deny`;
- [ ] проверен запрет self-approval для одного token principal; он не ошибочно заявлен как
      human-identity или полноценный two-person control;
- [ ] NetworkPolicy поставлена отдельно для каждого pool;
- [ ] `ACTIVE_SCAN_ALLOWED_*` соответствует действующему договору;
- [ ] raw nodes выделены и имеют аварийный сетевой kill switch;
- [ ] Nuclei templates закреплены и проверены;
- [ ] KEDA учитывает договорные rate limits;
- [ ] `/readyz`, DLQ, challenges, Redis pending и storage capacity мониторятся;
- [ ] `approval.request/grant/deny/resume/consume/revoke` экспортируются из audit, включая rejected
      self-approval, а живые lease keys контролируются по TTL/state;
- [ ] audit экспортируется за пределы Redis;
- [ ] restore drill выполнен;
- [ ] entity projector принимает только поддерживаемый `observation` contract.

## Связанные документы

- [Эксплуатация](OPERATIONS_RU.md)
- [Каталог входов и выходов](INPUTS_OUTPUTS_RU.md)
- [Архитектурные границы](ARCHITECTURE_BOUNDARIES.md)
- [Контракт исходного наблюдения](RAW_OBSERVATION_CONTRACT.md)

# Техническая спецификация автономного control plane

Статус: целевой контракт реализации, версия 1.  
Дата ревизии: 2026-07-16.  
Основная архитектура: [`ENTERPRISE_INTELLIGENCE_PLATFORM_ARCHITECTURE_RU.md`](ENTERPRISE_INTELLIGENCE_PLATFORM_ARCHITECTURE_RU.md).  
Исполняемый backlog: [`../TODO_RU.md`](../TODO_RU.md).

## 1. Граница решения

Эта спецификация описывает автономную выдачу policy lease, scope compiler,
broker-ы egress/account/session, Redis-координацию, graph outbox, LLM tool
gateway и защиту внутренней реализации платформы.

Я разделяю две разные задачи:

1. **Traffic confidentiality** — не раскрывать клиенту и партнёру внутренние
   API, topology, credentials, upstream endpoints, названия adapters и правила
   планирования.
2. **Low-noise assessment** — не создавать ручную нагрузку на SOC клиента,
   автоматически коррелируя известный тестовый трафик с подписанным
   `AssessmentRun`.

Ни одна из них не требует маскировать проверку под чужого пользователя,
автоматически менять identity после `403/CAPTCHA/WAF`, подделывать browser/TLS
fingerprint или скрывать событие от владельца защищаемой инфраструктуры.
Подобный механизм одновременно создаёт универсальный контур уклонения от
детектирования и поэтому в общий продукт не входит.

### 1.1. Режимы проверки клиента

| Режим | Источник данных | Воздействие на защиту | Автоматизация |
| --- | --- | --- | --- |
| `PASSIVE_INVENTORY` | CMDB, cloud APIs, EDR/SIEM, DNS, сертификаты, flow logs | Не генерирует активные probes | Полностью автономный |
| `LOW_IMPACT_ACTIVE` | Ограниченные service/TLS/HTTP probes | Сырые события защиты сохраняются; известный run автоматически маркируется | Полностью автономный в пределах grant |
| `DETECTION_VALIDATION` | Подписанный набор безопасных detection tests | События должны сработать; система измеряет coverage/latency | Автономный run + автоматическая сверка |
| `RED_TEAM_ROE` | Отдельный case-bound контур | Возможна скрытая тактика только по отдельным Rules of Engagement | Не часть фоновой платформы; независимое approval и oversight |

Так сотрудники SOC не обязаны вручную сопровождать каждый shard, но telemetry
не выключается и не стирается. Саботаж предотвращается не невидимостью трафика,
а независимым control plane, подписанными manifests, неизменяемым аудитом и
автоматической доставкой результата sponsor/compliance стороне.

## 2. Policy Engine

Policy plane состоит из трёх компонентов:

- typed compiler на Python строит неизменяемый `ExecutionPlan`;
- OPA/Cedar-подобный evaluator возвращает только `AUTO_ALLOW`, `DENY` или
  `HUMAN_APPROVAL_REQUIRED`, constraints и reason codes;
- KMS/HSM signer асимметрично подписывает одноразовый lease; workers имеют
  только public keys.

Policy DSL не генерирует команды и не меняет план. Caller передаёт typed
proposal, а trusted compiler выбирает adapter и строит все executable fields.

### 2.1. Pydantic-модели

```python
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
Count = Annotated[int, Field(ge=0)]


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ResourceBudget(FrozenModel):
    targets: Count = 0
    requests: Count = 0
    packets: Count = 0
    bytes: Count = 0
    runtime_seconds: Count = 0
    cost_micros: Count = 0


class BudgetWindow(FrozenModel):
    window: Literal["hour", "day", "month", "grant"]
    limit: ResourceBudget


class ScopeGrant(FrozenModel):
    kind: Literal["public_ipv4", "owner_assets", "source_records"]
    baseline_universe_digest: Digest
    compiler_policy_digest: Digest
    minimum_opt_out_revision: int = Field(ge=0)
    max_added_targets: Count = 0
    max_added_basis_points: int = Field(ge=0, le=10_000)
    allowed_jurisdictions: tuple[str, ...] = ()
    denied_asns: tuple[int, ...] = ()
    denied_manifest_digests: tuple[Digest, ...] = ()
    require_multi_collector: bool = True
    rpki_policy: Literal[
        "valid_only", "valid_or_stable_not_found"
    ] = "valid_or_stable_not_found"


class ToolGrant(FrozenModel):
    tool_id: str
    adapter_version: str
    image_digest: Digest
    binary_digest: Digest
    input_schema_digest: Digest
    capabilities: tuple[str, ...]
    config_profile_digests: tuple[Digest, ...]
    template_digests: tuple[Digest, ...] = ()


class EgressGrant(FrozenModel):
    route_id: str
    source_identity: str
    jurisdiction: str
    attestation_policy_digest: Digest


class ProgramGrant(FrozenModel):
    schema_version: Literal[2] = 2
    grant_id: UUID
    revision: int = Field(ge=1)
    tenant_id: str
    project_id: str
    contract_id: str
    program_id: str
    purpose: str
    valid_from: datetime
    valid_until: datetime
    revocation_epoch: int = Field(ge=0)
    scope: ScopeGrant
    tools: tuple[ToolGrant, ...]
    egress: tuple[EgressGrant, ...]
    budgets: tuple[BudgetWindow, ...]
    per_shard_budget: ResourceBudget
    policy_bundle_digest: Digest
    issuer: str
    key_id: str
    signature_algorithm: Literal["EdDSA", "ES256"]
    signature: str

    @model_validator(mode="after")
    def valid_interval(self) -> "ProgramGrant":
        if self.valid_until <= self.valid_from:
            raise ValueError("invalid grant validity interval")
        return self


class TargetManifestRef(FrozenModel):
    object_id: str                 # ID внутреннего CAS, не URL
    digest: Digest
    universe_digest: Digest
    opt_out_revision: int = Field(ge=0)
    target_count: Count
    shard_scheme_version: int = Field(ge=1)
    shard_id: str


class ToolRef(FrozenModel):
    tool_id: str
    adapter_version: str
    image_digest: Digest
    binary_digest: Digest
    input_schema_digest: Digest
    config_profile_digest: Digest
    template_digests: tuple[Digest, ...] = ()


class PlanStep(FrozenModel):
    step_id: str
    capability: str
    depends_on: tuple[str, ...] = ()
    tool: ToolRef
    target_manifest: TargetManifestRef
    egress_route_id: str
    reserved_budget: ResourceBudget
    adapter_input: dict[str, JsonValue]  # проверяется input_schema_digest
    timeout_seconds: int = Field(gt=0)
    output_schema_digest: Digest
    idempotency_key: Digest


class ExecutionPlan(FrozenModel):
    schema_version: Literal[2] = 2
    plan_id: UUID
    plan_digest: Digest
    grant_id: UUID
    grant_revision: int
    tenant_id: str
    project_id: str
    contract_id: str
    program_id: str
    purpose: str
    universe_digest: Digest
    opt_out_revision: int
    policy_bundle_digest: Digest
    steps: tuple[PlanStep, ...]
    created_at: datetime
    deadline: datetime
    stop_on_revocation_epoch: int
    decision_id: UUID


class ApprovalLeaseClaims(FrozenModel):
    schema_version: Literal[2] = 2
    lease_id: UUID
    nonce: str
    grant_id: UUID
    grant_revision: int
    plan_digest: Digest
    step_id: str
    step_digest: Digest
    target_manifest_digest: Digest
    universe_digest: Digest
    tenant_id: str
    project_id: str
    contract_id: str
    program_id: str
    purpose: str
    capability: str
    tool_image_digest: Digest
    template_digests: tuple[Digest, ...]
    egress_route_id: str
    executor_audience: tuple[str, ...]
    budget_reservation_id: UUID
    reserved_budget: ResourceBudget
    not_before: datetime
    expires_at: datetime
    max_uses: Literal[1] = 1
    fencing_token: int = Field(gt=0)
    revocation_epoch: int
    policy_decision_id: UUID


class ApprovalLease(FrozenModel):
    claims: ApprovalLeaseClaims
    key_id: str
    signature_algorithm: Literal["EdDSA", "ES256"]
    signature: str
```

Mutable состояние lease хранится отдельно от подписанных claims:

```text
ACTIVE -> BOUND -> CONSUMED
   |         |
   +-------> REVOKED
```

Подпись считается по RFC 8785/JCS или deterministic CBOR без `signature`.
Один lease разрешает один step/shard и атомарно claim/consume-ится перед ним.

### 2.2. Компиляция grant в plan

Вход compiler-а:

```text
grant_id + shard_ref + capability + logical operation +
tool/config/template digests + egress_route_id + requested budget
```

Алгоритм:

1. Проверить подпись grant, срок, contract state, policy digest и
   `revocation_epoch`.
2. Загрузить target manifest только из внутреннего content-addressed storage.
3. Доказать `manifest.targets subset-of grant.scope` и отсутствие пересечения
   с special/unallocated/opt-out/legal deny.
4. Проверить tool, adapter, image, binary, schema, config и template digests.
5. Проверить capability и egress route, включая свежую runtime attestation.
6. Оценить верхнюю границу ресурсов и проверить per-shard и периодические
   бюджеты.
7. Построить executable input только из compiler-owned typed fields. Shell,
   `argv`, `latest` tags, внешний manifest URL и runtime template body запрещены.
8. Канонизировать план, вычислить digest и записать immutable decision receipt.
9. Транзакционно зарезервировать бюджет.
10. Выдать lease на точные `plan + step + target manifest` digests.

```python
async def auto_authorize(proposal, now):
    grant = await grants.require_active(proposal.grant_id, now)
    verify_grant_signature(grant)
    require_current_revocation_epoch(grant)

    universe = await universes.require_signed(proposal.universe_digest)
    plan_body = await compiler.compile_subset(grant, universe, proposal)

    decision = await policy.evaluate(
        grant=grant,
        plan=plan_body,
        universe=universe,
        egress_attestation=await egress.attest(proposal.egress_route_id),
    )
    if decision.effect != "AUTO_ALLOW":
        return decision

    reservation = await budgets.try_reserve(
        contract_id=grant.contract_id,
        grant_id=grant.grant_id,
        upper_bound=plan_body.total_reserved_budget,
        idempotency_key=plan_body.idempotency_key,
    )
    if reservation is None:
        raise BudgetUnavailable()

    plan = seal_execution_plan(plan_body, decision)
    lease = await lease_issuer.issue_one_use(
        grant=grant,
        plan=plan,
        reservation=reservation,
        expires_at=min(plan.deadline, grant.valid_until),
    )
    await outbox.publish(plan, lease)
    return plan, lease
```

Новый capability, source, tool/template digest, egress, jurisdiction, output
class, scope drift или превышение бюджета приводит к `DENY` либо
`HUMAN_APPROVAL_REQUIRED`, а не к «мягкому» расширению плана.

## 3. Scope Compiler

### 3.1. Источники Target Universe

- RIPE RIS MRT RIB и updates;
- RouteViews как независимый collector project;
- IANA IPv4 Address Space и Special-Purpose registry;
- extended delegated statistics пяти RIR;
- локальный RPKI relying party с подписанным VRP snapshot;
- versioned operator/legal exclusions, opt-out и emergency complaint blocklist.

RIR allocation подтверждает управление адресным ресурсом, но не доступность.
BGP подтверждает наблюдаемую маршрутизацию, но не юридическую допустимость.
Scope compiler требует оба класса evidence.

### 3.2. Сборка universe

```python
def build_target_universe(inputs, policy, previous):
    raw = fetch_and_archive(inputs)
    verify_checksums_sizes_and_timestamps(raw)

    routes = parse_ipv4_unicast_mrt(raw.bgp_ribs)
    routes = apply_updates_until_cutoff(routes, raw.bgp_updates)
    evidence = aggregate_by_prefix_and_origin(routes)
    allocation = parse_rir_and_iana_allocations(raw.registries)
    rpki = validate_origins(evidence, raw.validated_vrps)

    accepted = PrefixSet()
    quarantine = PrefixSet()
    quarantine_records = []

    for route in canonical_route_order(evidence):
        reasons = []
        if not route.has_collector_and_peer_diversity(policy):
            reasons.append("INSUFFICIENT_VISIBILITY")
        if not route.has_minimum_dwell(previous, policy):
            reasons.append("NEW_OR_UNSTABLE_ROUTE")
        if route.has_origin_conflict_or_leak_signal():
            reasons.append("ORIGIN_OR_ROUTE_ANOMALY")
        if not allocation.covers(route.prefix):
            reasons.append("NO_ALLOCATION_EVIDENCE")
        if rpki[route].state == "INVALID":
            reasons.append("RPKI_INVALID")
        if rpki[route].state == "NOT_FOUND" and policy.valid_only:
            reasons.append("RPKI_NOT_FOUND")

        if reasons:
            quarantine.add(route.prefix)
            quarantine_records.append((route, reasons))
        else:
            accepted.add(route.prefix)

    hard_deny = PrefixSet.union_all(
        raw.iana_unallocated,
        raw.iana_special_default_deny,
        raw.operator_and_legal_deny,
        raw.opt_out_effective,
        raw.emergency_complaint_blocklist,
    )

    # Quarantined more-specific вычитается даже при accepted aggregate.
    eligible = accepted.subtract(hard_deny).subtract(quarantine)
    assert eligible.is_disjoint(hard_deny)

    return seal_universe(
        eligible=eligible,
        quarantine=quarantine_records,
        input_hashes=raw.hashes,
        policy_digest=policy.digest,
        opt_out_revision=raw.opt_out_revision,
        exact_target_count=eligible.cardinality(),
    )
```

Правила fail-closed:

- один collector или новый announcement не расширяет universe;
- diversity считается по collector projects и peer ASN;
- новый prefix, смена origin, route leak signal и `RPKI INVALID` сначала идут
  в quarantine;
- `NOT_FOUND` допускается только при стабильной multi-collector видимости и
  registry evidence, если policy это разрешает;
- unannounced allocated ranges не входят в routable universe;
- opt-out применяется одновременно к manifest, scheduler и egress firewall;
- новая opt-out revision отзывает не начатые leases и останавливает
  пересекающийся active step через revocation channel.

### 3.3. Канонизация, hash и shards

CIDR переводятся в непересекающиеся intervals, сортируются по network address и
prefix length, разбиваются на фиксированные chunks. Из chunk SHA-256 строится
Merkle root. Header кодируется JCS/deterministic CBOR и подписывается KMS.

```text
TargetUniverseHeader
  generated_at / valid_until
  compiler_version / compiler_policy_digest
  input_artifacts[source, collector, observed_at, serial, sha256]
  baseline_universe_digest
  opt_out_revision
  eligible/quarantine/deny Merkle roots
  exact_target_count
```

Количество workers не должно определять shards. Используется фиксированное
число virtual shards:

```python
def virtual_shard(granule_id: bytes, seed: bytes, count: int) -> int:
    digest = hmac_sha256(seed, granule_id)
    return int.from_bytes(digest[:8], "big") % count
```

`seed = KDF(grant_id, campaign_kind, shard_scheme_version)`. Idempotency key:

```text
SHA256(grant_id | universe_digest | probe_profile_digest |
       shard_scheme_version | shard_id | campaign_epoch)
```

### 3.4. Freshness и бюджет

Scheduler сначала отбрасывает shard, если grant/snapshot/opt-out устарели,
существует active lease, backoff не истёк или upper-bound не помещается во все
budget windows. Затем сортирует допустимые shards:

```text
overdue -> earliest next_due_at -> change signal -> program priority
        -> oldest successful observation -> lower estimated cost
```

Между программами используется weighted deficit round-robin. Бюджет проходит
`reserve upper bound -> execute -> settle actual -> release unused`. При crash
неизвестный расход временно считается равным зарезервированной верхней границе.

## 4. ApprovedProxyRegistry и AccountBroker

PostgreSQL хранит авторитетный каталог; Redis — runtime leases, capacity,
cooldown, quota и fencing; Vault — credentials; WORM audit — изменения и
выдачи. Job и публичный API видят только opaque handles.

```python
from enum import StrEnum
from uuid import UUID


class ResourceState(StrEnum):
    AVAILABLE = "available"
    LEASED = "leased"
    COOLDOWN = "cooldown"
    QUARANTINED = "quarantined"
    RETIRED = "retired"


class ApprovedProxy(FrozenModel):
    proxy_id: UUID
    tenant_id: UUID
    contract_id: UUID
    gateway_backend_ref: str
    credential_ref: str | None
    transport: Literal["private_gateway", "http_connect", "socks5"]
    allowed_source_ids: frozenset[str]
    allowed_origin_ids: frozenset[str]
    allowed_jurisdictions: frozenset[str]
    max_concurrency: int = Field(ge=1, le=1000)
    state: ResourceState
    revision: int = Field(ge=1)
    valid_from: datetime
    valid_until: datetime


class ProxyLease(FrozenModel):
    route_handle: str              # endpoint/credentials отсутствуют
    proxy_id: UUID
    source_id: str
    origin_id: str
    plan_digest: Digest
    fence: int
    expires_at: datetime
    registry_revision: int


class QuotaWindow(FrozenModel):
    dimension: Literal["requests", "records", "bytes", "cost_micros"]
    period_seconds: int = Field(ge=1)
    limit: int = Field(ge=0)


class ApprovedAccount(FrozenModel):
    account_id: UUID
    tenant_id: UUID
    contract_id: UUID
    source_id: str
    credential_ref: str
    quota_scope_id: str
    allowed_operations: frozenset[str]
    max_concurrency: int = Field(ge=1)
    pooling_permitted_by_contract: bool
    quota_windows: tuple[QuotaWindow, ...]
    state: ResourceState
    revision: int
    valid_until: datetime
```

### 4.1. Классификация результата

Классификацию выполняет egress gateway: worker не может надёжно отличить proxy
`502` от origin `502`.

```python
class OutcomeClass(StrEnum):
    SUCCESS = "success"
    PROXY_CONNECT_TIMEOUT = "proxy_connect_timeout"
    PROXY_TCP_RESET = "proxy_tcp_reset"
    PROXY_TUNNEL_FAILURE = "proxy_tunnel_failure"
    PROXY_AUTH_FAILURE = "proxy_auth_failure"
    ORIGIN_TIMEOUT = "origin_timeout"
    ORIGIN_5XX = "origin_5xx"
    ORIGIN_429 = "origin_429"
    ORIGIN_401 = "origin_401"
    ORIGIN_403 = "origin_403"
    ORIGIN_CHALLENGE = "origin_challenge"
    ORIGIN_TLS_INVALID = "origin_tls_invalid"


class EgressOutcome(FrozenModel):
    outcome: OutcomeClass
    response_started: bool
    gateway_attestation: str
    retry_after_seconds: int | None = None
    status_code: int | None = None
```

| Outcome | Proxy | Account/quota | Действие |
| --- | --- | --- | --- |
| Proxy connect/tunnel failure до ответа | bounded cooldown и максимум два failover | без изменений | повтор через другой approved route |
| Proxy `407`/cert mismatch | quarantine | без изменений | ops alert |
| Origin `5xx` | не менять | не менять | backoff/circuit breaker |
| Origin `429` | не менять | cooldown реального quota scope | соблюдать `Retry-After` |
| Origin `401` | не менять | credential quarantine | `SUSPENDED_AUTH` |
| Origin `403` | не менять | не ротировать | `SUSPENDED_ACCESS_POLICY` |
| CAPTCHA/WAF | не менять | не ротировать | `SUSPENDED_CHALLENGE` |
| TLS invalid | не менять | без изменений | fail-closed |

```python
async def execute_with_transport_failover(operation, registry, lease_request):
    for _ in range(3):
        route = await registry.acquire(lease_request)
        result = await operation(route.route_handle)
        await registry.report(route, result)

        transport_only = (
            result.outcome in {
                OutcomeClass.PROXY_CONNECT_TIMEOUT,
                OutcomeClass.PROXY_TCP_RESET,
                OutcomeClass.PROXY_TUNNEL_FAILURE,
            }
            and not result.response_started
        )
        if not transport_only:
            return result
    raise ApprovedEgressUnavailable()
```

Общий `aiohttp.ClientError` не доказывает неисправность proxy. Нужна подписанная
gateway attestation с `failure_stage=proxy_connect|proxy_tunnel` и
`response_started=false`.

### 4.2. Account quotas

`quota_scope_id` отражает реальный предел провайдера. Операция резервируется
атомарно сразу в:

1. contract-wide budget;
2. source/provider quota;
3. account quota, если она документированно независима;
4. concurrency bucket;
5. monetary entitlement.

Другой account допустим только если договор явно разрешает pooling. `429` без
доказанной независимости account quotas блокирует общий `quota_scope_id`, а не
переключает identity. Reservation после выполнения превращается в committed
usage; неизвестное использование после crash учитывается консервативно.

## 5. BrowserCompatibilityProfile и SessionRef

Профиль обеспечивает воспроизводимость и совместимость. В нём нет генератора
canvas/WebGL, произвольного JA3, stealth-плагина или runtime-смены identity.

```python
class BrowserProfileState(StrEnum):
    CANDIDATE = "candidate"
    CANARY = "canary"
    STABLE = "stable"
    DRAINING = "draining"
    REVOKED = "revoked"


class BrowserCompatibilityProfile(FrozenModel):
    profile_id: str
    version: int
    profile_digest: Digest
    image_digest: Digest
    image_signature_ref: str
    playwright_version: str
    browser_engine: Literal["chromium", "firefox", "webkit"]
    browser_revision: str
    locale: str
    timezone_id: str
    viewport_width: int = Field(ge=800, le=3840)
    viewport_height: int = Field(ge=600, le=2160)
    color_scheme: Literal["light", "dark", "no-preference"]
    reduced_motion: Literal["reduce", "no-preference"]
    browser_default_user_agent: Literal[True] = True
    ca_bundle_ref: str
    allowed_origin_ids: frozenset[str]
    allowed_permissions: frozenset[str]
    download_max_bytes: int
    navigation_timeout_ms: int
    state: BrowserProfileState


class SessionRef(FrozenModel):
    session_ref: str
    tenant_id: UUID
    contract_id: UUID
    source_id: str
    origin_ids: frozenset[str]
    account_handle: str | None
    browser_profile_digest: Digest
    session_store_ref: str
    created_at: datetime
    expires_at: datetime
    max_idle_seconds: int
    fence: int
```

Выбор профиля:

1. `SourceProfile` содержит allowlist profile digests.
2. Для новой сессии stable/canary выбирается детерминированно через HMAC от
   `tenant + source + session`.
3. Digest закрепляется до истечения `SessionRef`.
4. Смена профиля внутри активной сессии запрещена.

Обновление проходит `signed image -> SBOM/security scan -> fixtures -> owner
test environment -> CANDIDATE -> CANARY -> STABLE -> DRAINING`. Rollback меняет
указатель только для новых сессий; существующие дренируются, кроме срочного
отзыва уязвимого image.

```python
async def create_context(browser, profile):
    return await browser.new_context(
        locale=profile.locale,
        timezone_id=profile.timezone_id,
        viewport={
            "width": profile.viewport_width,
            "height": profile.viewport_height,
        },
        color_scheme=profile.color_scheme,
        reduced_motion=profile.reduced_motion,
        ignore_https_errors=False,
        accept_downloads=False,
        # user_agent намеренно остаётся browser default.
    )
```

Cookie/storage state читает только Session Broker; job result его не содержит.

## 6. Challenge integration

Универсальный adapter для автоматического решения production CAPTCHA через
2Captcha/CapSolver не входит в этот контур. Он является общим механизмом обхода
защиты, даже если конкретный deployment заявлен как разрешённый.

Автоматически поддерживаются только owner-issued тестовые механизмы:

- `OWNER_TEST_API`;
- `OWNER_BYPASS_TOKEN`;
- test site key, официально выданный владельцем для staging/assessment lane.

Grant привязывается к exact `source_id + origin_id + SessionRef + challenge
nonce + plan digest`, имеет короткий TTL и single use. Сам token не выходит из
broker/adapter.

```python
class OwnerChallengeRequest(FrozenModel):
    source_id: str
    origin_id: str
    session_ref: str
    challenge_nonce: str
    plan_digest: Digest
    idempotency_key: str


class OwnerChallengeGrant(FrozenModel):
    grant_id: str
    token_ref: str
    source_id: str
    origin_id: str
    session_ref: str
    challenge_nonce: str
    expires_at: datetime
    max_uses: Literal[1] = 1
    owner_attestation: str
```

```python
import aiohttp
import ssl


class OwnerChallengeGrantClient:
    def __init__(self, endpoint: str, ssl_context: ssl.SSLContext, identity):
        self.endpoint = endpoint
        self.ssl_context = ssl_context
        self.identity = identity
        self.timeout = aiohttp.ClientTimeout(total=10)

    async def request_grant(self, req: OwnerChallengeRequest):
        headers = {
            "Authorization": f"Bearer {await self.identity.get()}",
            "Idempotency-Key": req.idempotency_key,
        }
        connector = aiohttp.TCPConnector(ssl=self.ssl_context)
        async with aiohttp.ClientSession(
            connector=connector, timeout=self.timeout
        ) as client:
            async with client.post(
                self.endpoint,
                headers=headers,
                json=req.model_dump(mode="json"),
            ) as response:
                if response.status == 429:
                    raise OwnerProviderBackoff(parse_retry_after(response.headers))
                if response.status in {401, 403}:
                    raise OwnerEntitlementRejected()
                if 500 <= response.status <= 599:
                    raise OwnerProviderUnavailable()
                if response.status != 201:
                    raise OwnerGrantRejected()
                grant = OwnerChallengeGrant.model_validate(await response.json())

        if (
            grant.source_id != req.source_id
            or grant.origin_id != req.origin_id
            or grant.session_ref != req.session_ref
            or grant.challenge_nonce != req.challenge_nonce
        ):
            raise OwnerGrantBindingMismatch()
        return grant
```

Один повтор разрешён только по явно retryable owner API code. Второй invalid
token переводит узкую область в `SUSPENDED_CHALLENGE`; переключение provider,
proxy или account запрещено. Audit хранит grant ID, binding, attestation и
outcome, но не token.

## 7. HTTP recovery и source suspension

```python
import email.utils
import random
from datetime import timezone


def parse_retry_after(headers, now=None):
    value = headers.get("Retry-After")
    if not value:
        return None
    now = now or datetime.now(timezone.utc)
    try:
        return max(0, min(int(value), 86_400))
    except ValueError:
        parsed = email.utils.parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return max(0, min(int((parsed - now).total_seconds()), 86_400))


def full_jitter(attempt: int, base=0.5, cap=30.0):
    return random.uniform(0.0, min(cap, base * (2**attempt)))
```

Circuit breaker key:

```text
tenant + contract + source + operation + quota_scope
```

Начальный profile: пять transport/origin-5xx failures за 60 секунд открывают
circuit на 60 секунд, затем допускается один half-open probe. Порог должен
настраиваться по SourceProfile и подтверждаться нагрузочными тестами.

```text
ACTIVE
  -> BACKOFF / CIRCUIT_OPEN
  -> SUSPENDED_CHALLENGE
  -> SUSPENDED_AUTH
  -> SUSPENDED_ACCESS_POLICY
  -> SUSPENDED_TLS
  -> QUARANTINED_SCHEMA
```

`429` переносит job в delayed ZSET до `Retry-After`; worker не занимает slot
через `sleep`. `403/CAPTCHA/WAF` приостанавливает минимальный ключ
`tenant/source/session/operation`; остальные потоки продолжаются.

```python
async def notify_state_once(redis, bus, scope_key, state, revision, payload):
    key = f"notify:{scope_key}:{state}:{revision}"
    if await redis.set(key, "1", nx=True, ex=86_400):
        await bus.publish(
            "operator.notifications",
            {"event_id": key, "state": state, "revision": revision, **payload},
        )
```

Новая нотификация появляется только при новой state revision либо после
успешного recovery и повторного перехода.

## 8. Redis coordination

Redis хранит control state, но не target payload, credentials или raw evidence.

```text
scan:shards:v1 / group scanner-v1       Streams consumer group
shard:{campaign}:<id>                   state/version/fence/checkpoint
lease:{campaign}:<id>                   short TTL binding
fence:{campaign}:<id>                   monotonic fencing token
budget:{grant}:<period>:<dimension>      limit/reserved/committed
source:{tenant}:<source>:<scope>:state   state + revision
campaign:<id>:due                       next-run ZSET
notify:<scope>:<state>:<revision>        dedupe
```

Stream несёт только `plan_ref`, digest, shard ID, lease ID, budget upper bound и
deadline. Manifest и checkpoint лежат в content-addressed storage. Delivery —
at-least-once; IDs детерминированы:

```text
action_id      = SHA256(plan_digest | shard_id | probe_id)
observation_id = SHA256(action_id | target | port | protocol)
```

### 8.1. Атомарный claim

В Redis Cluster все ключи script-а используют один hash tag
`{campaign_uuid}`.

```lua
-- KEYS: shard, lease, fence, budget, source_state
-- ARGV: worker, now_ms, ttl_ms, plan_digest, expected_version,
--       requested_targets, target_limit, lease_payload

local source_state = redis.call("GET", KEYS[5])
if source_state and source_state ~= "active" then
  return {"ERR", "SOURCE_NOT_ACTIVE"}
end
if redis.call("EXISTS", KEYS[2]) == 1 then
  return {"ERR", "LEASE_ALREADY_CLAIMED"}
end

local state = redis.call("HGET", KEYS[1], "state")
local version = redis.call("HGET", KEYS[1], "version")
if state ~= "ready" and state ~= "retry" then
  return {"ERR", "SHARD_NOT_CLAIMABLE"}
end
if version ~= ARGV[5] then
  return {"ERR", "SHARD_VERSION_MISMATCH"}
end

local reserved = tonumber(redis.call("HGET", KEYS[4], "reserved_targets") or "0")
local committed = tonumber(redis.call("HGET", KEYS[4], "committed_targets") or "0")
local requested = tonumber(ARGV[6])
local limit = tonumber(ARGV[7])
if reserved + committed + requested > limit then
  return {"ERR", "BUDGET_EXCEEDED"}
end

local fence = redis.call("INCR", KEYS[3])
redis.call("HINCRBY", KEYS[4], "reserved_targets", requested)
redis.call("HSET", KEYS[1],
  "state", "running", "worker_id", ARGV[1],
  "plan_digest", ARGV[4], "fence", fence,
  "version", tonumber(ARGV[5]) + 1, "claimed_at_ms", ARGV[2])
redis.call("SET", KEYS[2], ARGV[8], "PX", ARGV[3], "NX")
return {"OK", fence}
```

Production script резервирует сразу targets, packets, bytes, runtime, cost и
concurrency. Если одно измерение не проходит, ничего не меняется.

### 8.2. Worker loop и recovery

```python
async def scanner_loop(redis, plan_store, verifier, runner, sink):
    while True:
        batches = await redis.xreadgroup(
            groupname="scanner-v1",
            consumername=workload_instance_id(),
            streams={"scan:shards:v1": ">"},
            count=8,
            block=5_000,
        )
        for _, messages in batches:
            for message_id, fields in messages:
                envelope = ShardEnvelope.model_validate_json(fields["payload"])
                plan = await plan_store.get(envelope.plan_ref)
                verify_digest(plan, envelope.plan_digest)
                lease = await verifier.verify(envelope.approval_lease_id, plan)
                claim = await claim_shard_atomically(redis, envelope, lease)

                if not claim.ok:
                    await reschedule_or_reject(envelope, claim)
                    await redis.xack("scan:shards:v1", "scanner-v1", message_id)
                    continue

                try:
                    batch = await runner.run_bounded(
                        plan, fence=claim.fence, deadline=lease.expires_at
                    )
                    await sink.put_idempotent_batch(
                        batch, action_id=envelope.action_id, fence=claim.fence
                    )
                    await settle_budget(envelope, batch.usage, claim.fence)
                    await mark_completed(envelope, claim.fence)
                    await redis.xack("scan:shards:v1", "scanner-v1", message_id)
                except RetryableFailure as error:
                    await conservatively_settle(envelope, error.known_usage)
                    await schedule_retry_with_new_policy_lease(envelope, error)
                    await redis.xack("scan:shards:v1", "scanner-v1", message_id)
```

`XAUTOCLAIM` забирает stale pending. Recovery получает новый policy lease и
новый fence; старый lease не продлевается heartbeat-ом. Evidence sink отвергает
старый fence. ACK выполняется только после durable evidence/outbox commit.

## 9. Transactional outbox и Neo4j

PostgreSQL остаётся источником истины. Neo4j — пересобираемая projection. Fact и
outbox event создаются в одной транзакции.

```sql
CREATE TABLE graph_outbox (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id uuid NOT NULL UNIQUE,
    tenant_id uuid NOT NULL,
    project_id uuid NOT NULL,
    case_id uuid,
    aggregate_id uuid NOT NULL,
    aggregate_version bigint NOT NULL,
    event_type text NOT NULL,
    schema_version smallint NOT NULL,
    visibility_domain text NOT NULL,
    payload jsonb NOT NULL,
    payload_sha256 bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, aggregate_id, aggregate_version)
);

CREATE TABLE graph_outbox_delivery (
    event_id uuid NOT NULL REFERENCES graph_outbox(event_id),
    consumer text NOT NULL,
    state text NOT NULL CHECK
      (state IN ('PENDING','LEASED','RETRY','APPLIED','QUARANTINED')),
    lease_owner text,
    lease_until timestamptz,
    attempt integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    last_error_code text,
    applied_at timestamptz,
    PRIMARY KEY (event_id, consumer)
);
```

Materializers claim rows через `FOR UPDATE SKIP LOCKED`. Недоступность Neo4j не
блокирует запись факта.

### 9.1. Идемпотентность

```cypher
CREATE CONSTRAINT projection_event_id IF NOT EXISTS
FOR (e:ProjectionEvent) REQUIRE e.event_id IS UNIQUE;

CREATE CONSTRAINT entity_graph_key IF NOT EXISTS
FOR (e:Entity) REQUIRE e.graph_key IS UNIQUE;
```

PII не входит открытым текстом в `graph_key`:

```text
graph_key = base64url(HMAC-SHA256(tenant_graph_key,
                                  entity_type | canonical_identifier))
```

Одна Neo4j transaction сначала `MERGE`-ит `ProjectionEvent`. Если marker уже
`APPLIED`, повтор — no-op; если тот же event ID имеет другой payload hash,
событие уходит в quarantine. После allowlisted Cypher projection marker
переходит в `APPLIED`. Payload никогда не содержит Cypher.

### 9.2. Confidence и evidence

Relationship содержит:

```text
relation_id / kind
valid_from / valid_to / observed_at / recorded_at
confidence / confidence_method / method_version
support_count / independent_source_count
evidence_set_digest / claim_id / status
visibility_domain / projection_version
```

Полный список `RawObservation` хранится в PostgreSQL `claim_evidence`. В Neo4j
остаются digest, counts и несколько policy-filtered preview handles. Новая
модель создаёт новую версию claim; противоречащие claims сохраняются как
`asserted`, `disputed` или `superseded`.

Прямой Cypher клиенту и LLM запрещён. Graph Gateway принимает typed DSL и сам
добавляет tenant/project/case/purpose/visibility predicates, max depth/nodes,
timeout и cost ceiling.

## 10. Typed LLM Tool Gateway

Публичная поверхность продукта:

```text
POST /v1/intelligence/query
GET  /v1/intelligence/runs/{opaque_run_handle}
GET  /v1/intelligence/evidence/{opaque_evidence_handle}
```

LLM не видит Redis/Neo4j/scanner endpoints, upstream names, Kubernetes service
names, Vault refs, image digests или credentials.

```python
class SearchInventoryArgs(FrozenModel):
    terms: list[str] = Field(default_factory=list, max_length=16)
    asset_types: list[
        Literal["ip", "domain", "service", "certificate", "organization"]
    ] = Field(default_factory=list, max_length=8)
    fields: list[
        Literal["display_name", "service_summary", "technology",
                "risk_summary", "first_seen", "last_seen"]
    ] = Field(default_factory=list, max_length=16)
    limit: int = Field(default=50, ge=1, le=200)
    cursor: str | None = None


class ExpandGraphArgs(FrozenModel):
    seed_handles: list[str] = Field(min_length=1, max_length=20)
    edge_kinds: list[str] = Field(default_factory=list, max_length=12)
    direction: Literal["in", "out", "both"] = "both"
    max_depth: int = Field(default=1, ge=1, le=3)
    max_nodes: int = Field(default=100, ge=1, le=500)


class ProposePlanArgs(FrozenModel):
    capability: Literal[
        "inventory.refresh", "asset.safe_probe", "licensed_source.query"
    ]
    target_handles: list[str] = Field(min_length=1, max_length=1000)
    requested_outputs: list[
        Literal["service_metadata", "tls_metadata", "risk_refresh",
                "source_record"]
    ]
    budget: ResourceBudget
    rationale: str = Field(max_length=1000)
```

У модели нет tools `run_shell`, `fetch_url`, `run_cypher`, `unwrap_secret` или
`invoke_connector`. Opaque target handles разрешаются сервером; модель не
передаёт URL/CIDR в executor.

```python
async def invoke(call, actor):
    spec = TOOL_REGISTRY[call.name]
    args = spec.input_model.model_validate(call.arguments)
    decision = await policy.authorize_tool(
        actor=actor,
        capability=spec.required_capability,
        resources=spec.extract_handles(args),
        estimated_cost=spec.estimate_cost(args),
    )
    decision.require_allow()
    result = await spec.handler(args=args, enforced_scope=decision.scope)
    return await output_policy.filter(result, actor, decision)
```

### 10.1. Proposal в execution

```text
PlanProposal
 -> resolve opaque handles and freeze target snapshot
 -> signed adapter catalog
 -> ExecutionPlan compiler
 -> policy evaluation against Grant
 -> atomic budget reservation
 -> one-use machine ApprovalLease
 -> scheduler outbox
```

LLM только предлагает. `AUTO_ALLOW` выдаёт policy engine при точном попадании в
Grant; новый capability/source/output class/tool/egress или превышение бюджета
даёт deny/human review.

Пример внешнего запроса:

```json
{
  "question": "Какие сервисы компании X требуют повторной проверки?",
  "workspace_handle": "wsp_v1_z7X...",
  "case_handle": "case_v1_Rp4...",
  "purpose_code": "authorized_asset_risk_review",
  "allow_action_proposals": true
}
```

Tenant и actor берутся из authenticated context, а не body. Ответ содержит
claims, confidence, evidence handles, redactions и opaque run handle, но не
scanner name, internal endpoint, egress route, SecretRef или plan internals.

## 11. Traffic Confidentiality Plane

### 11.1. Server-side execution и opaque API

Клиент выбирает только versioned logical operation. Он не может передать
произвольный URL, headers/cookies, proxy, account, browser flags, CLI/DSL или
template body. Public API/BFF возвращает job/result/evidence handles.

Все adapters, plan compiler, brokers и storage остаются server-side. Internal
services — `ClusterIP` без public Ingress. Для клиентов используется private
connectivity либо публичный BFF с OIDC/MFA и DPoP/mTLS binding.

Opaque handle — случайные 256 бит; server-side запись связывает его с tenant,
actor/session, audience, resource digest, TTL, max uses и fence. Handle никогда
не пересылается upstream source.

### 11.2. Workload identity и private egress

Примеры SPIFFE IDs:

```text
spiffe://prod.example/ns/control/sa/policy-engine
spiffe://prod.example/ns/workers/sa/source-adapter
spiffe://prod.example/ns/egress/sa/egress-gateway
spiffe://prod.example/ns/control/sa/session-broker
```

Каждый internal RPC проверяет SVID trust domain, namespace/service account,
method capability, tenant/project binding, plan/lease digest и revocation epoch.
Статические shared bearer tokens между pods не используются.

Egress mediator независимо проверяет exact origin, scheme, port, SNI, DNS и
resolved IP; private/link-local/metadata/loopback блокируются. Каждый redirect
проверяется заново. TLS verification включена, trust bundle приходит только из
signed SourceProfile. Route handle привязан к plan/source/origin/workload/fence
и TTL.

### 11.3. Header stripping и secret injection

Public gateway удаляет пользовательские transport headers. Adapter строит
новый request с нуля, а credential injector добавляет разрешённый secret только
для exact origin непосредственно перед egress.

Удаляются:

```text
Proxy-Authorization / Proxy-Connection / Connection / TE / Trailer / Upgrade
Forwarded / X-Forwarded-* / Via / X-Internal-* / X-Plan-* / X-Lease-*
Cookie и Authorization, если их явно не добавил broker для exact origin
```

`Set-Cookie` получает Session Broker, а не клиент или job log. Internal trace и
lease IDs передаются mediator-у по отдельному mTLS control channel, а не в
upstream headers.

### 11.4. Минимизация внешнего раскрытия

- удалить `Server`, `X-Powered-By`, внутренние hostnames, versions и stack traces;
- стабильная публичная taxonomy ошибок вместо текста internal exceptions;
- внешний request ID отображается во внутренний trace ID только server-side;
- downloads идут через policy-aware gateway, не presigned bucket URL напрямую;
- DLP/field-level masking до выдачи результата;
- per-client quotas и обнаружение массового enumeration/schema discovery;
- derived report получает signed recipient-specific watermark;
- raw evidence никогда не watermark-ится и не меняется;
- canary tokens допустимы только в собственных test/vault environments, не в
  данных клиента, upstream requests или evidence.

### 11.5. Anti-tamper

- KMS signatures для grants, plans, leases, registries и checkpoints;
- gateway не доверяет worker-у в вопросе разрешённого origin;
- image digest + Sigstore/admission policy + SBOM;
- non-root/read-only/seccomp/AppArmor, без runtime package manager и shell;
- old lease становится недействителен после revocation epoch;
- fence проверяют evidence sink и budget reconciliation;
- audit canonicalized, hash-chained и экспортируется в WORM;
- broker APIs доступны только конкретным SPIFFE identities;
- analyst и LLM не могут вызвать broker напрямую.

## 12. Zero-touch low-noise assessment

Цель — не заставлять SOC вручную сопровождать платформу, не выключая и не
обманывая защиту.

### 12.1. Подписанный AssessmentRun

Перед каждым active run control plane публикует в отдельный correlation API:

```text
run_id / plan_digest / grant_id / contract_id
target_manifest_digest / probe_profile_digest
exact time window / approved egress identities
expected telemetry classes / max volume
policy revision / KMS signature / revocation epoch
```

SIEM/SOAR connector проверяет подпись и автоматически маркирует совпавшие
events как `AUTHORIZED_ASSESSMENT`. Raw events не удаляются и не подавляются:
они уходят в отдельный index/queue с retention и агрегированным dashboard.

Событие считается известным только при полном совпадении run window, egress
identity, target scope и telemetry class. Один source IP или пользовательский
header недостаточен: их можно подделать. Несовпавшее событие остаётся обычным
security incident.

### 12.2. Автоматическая сверка

```text
signed run manifest
 -> scheduler starts bounded steps
 -> telemetry connector receives security events
 -> correlation engine matches exact run evidence
 -> expected event: tag + separate route + no pager
 -> unexpected event: ordinary incident path
 -> run end: compare planned probes, observations and detections
 -> signed coverage report to sponsor/compliance
```

Это снимает постоянную ручную нагрузку. При этом `DETECTION_VALIDATION` измеряет
долю детектов, latency, false negative и неожиданное воздействие; отсутствие
alert становится результатом теста, а не поводом скрывать трафик.

### 12.3. Защита от внутреннего саботажа

- grant подписывает sponsor/security owner вне локальной команды эксплуатации;
- локальный SOC не может менять target manifest, tool digest или итоговые facts;
- pause/kill switch остаётся для аварийной безопасности, но требует reason code
  и пишет неизменяемый audit; необоснованная остановка видна sponsor-у;
- результаты и coverage checkpoints автоматически доставляются sponsor,
  compliance и владельцу договора;
- изменение correlation rules требует separation of duties и dual control;
- source telemetry и platform receipts сверяются независимо;
- удаление/ретенция подчиняются договору и privacy policy, а не локальному
  администратору.

### 12.4. Что не используется

- смена proxy/account/profile после `403`, CAPTCHA или WAF;
- генерация canvas/WebGL/TLS fingerprints для уклонения;
- скрытый User-Agent или маскировка под сторонний продукт;
- удаление/подавление raw security telemetry;
- бессрочный «allow all» для scanner IP;
- непрерывный covert red-team режим без отдельного case/ROE.

Если клиенту нужна именно проверка способности сотрудников и SOC обнаруживать
скрытую активность, это отдельный `RED_TEAM_ROE` engagement с ограниченным
сроком, целями, safety contacts, stop conditions и независимым отчётом. Его
тактики не превращаются в фоновую возможность общей платформы.

## 13. Kubernetes deployment boundary

Минимальные namespaces/node pools:

```text
control        policy, grants, plans, scheduler, budget, audit outbox
api            external BFF and query gateway
workers-http   source adapters
workers-browser
workers-scan   dedicated raw-capability pool
egress         mediator, Proxy Core client, credential injector
entity         mapping/extraction/resolution
serving        search/graph/query gateways
ai             model and typed tool gateways
```

Везде default-deny NetworkPolicy. `workers-*` могут обращаться к origin только
через egress mediator; management API Proxy Core доступен только control/egress
identities. Raw scanner pool изолирован отдельно и не использует HTTP Proxy Core
как транспорт пакетного scan.

SLO, которые обязательны до production:

- policy/lease issuance и revocation latency;
- budget reservation correctness;
- stale shard recovery и duplicate rate;
- opt-out propagation и egress deny latency;
- challenge/source suspension isolation;
- correlation false-match/false-miss rate;
- WORM audit lag и continuity;
- cross-tenant leakage tests;
- kill-switch completion;
- projection replay consistency.

## 14. Первичные технические источники

- [RIPE RIS MRT](https://ris.ripe.net/docs/mrt/)
- [RouteViews API](https://api.routeviews.org/docs/)
- [IANA IPv4 Address Space](https://www.iana.org/assignments/ipv4-address-space/ipv4-address-space.xhtml)
- [IANA IPv4 Special-Purpose Registry](https://www.iana.org/assignments/iana-ipv4-special-registry/iana-ipv4-special-registry.xhtml)
- [RFC 8481: RPKI origin validation terminology](https://www.rfc-editor.org/rfc/rfc8481.html)
- [Redis Streams и consumer groups](https://redis.io/docs/latest/develop/data-types/streams/)
- [Playwright BrowserContext](https://playwright.dev/python/docs/api/class-browsercontext)
- [Neo4j `MERGE`](https://neo4j.com/docs/cypher-manual/current/clauses/merge/)
- [SPIFFE Workload API](https://spiffe.io/docs/latest/spiffe-specs/spiffe_workload_api/)
- [Vault response wrapping](https://developer.hashicorp.com/vault/docs/concepts/response-wrapping)

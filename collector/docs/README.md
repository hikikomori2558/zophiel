# Документация проекта

Это оглавление первичной документации слоя сбора и оркестрации. Если нужно понять проект с
нуля, читай в указанном ниже порядке.

## Основной маршрут

1. [`SYSTEM_OVERVIEW_RU.md`](SYSTEM_OVERVIEW_RU.md) — зачем нужна система, из чего она состоит и чего пока не умеет.
2. [`ENTERPRISE_INTELLIGENCE_PLATFORM_ARCHITECTURE_RU.md`](ENTERPRISE_INTELLIGENCE_PLATFORM_ARCHITECTURE_RU.md) — целевая Shodan/Censys-подобная архитектура, continuous scan, approval, inventory, graph, AI, risk и поэтапная реализация.
3. [`AUTONOMOUS_CONTROL_PLANE_TECHNICAL_SPEC_RU.md`](AUTONOMOUS_CONTROL_PLANE_TECHNICAL_SPEC_RU.md) — Pydantic-контракты, scope compiler, brokers, Redis, graph/LLM gateway, traffic confidentiality и zero-touch assessment correlation.
4. [`ARCHITECTURE_BOUNDARIES.md`](ARCHITECTURE_BOUNDARIES.md) — где заканчивается acquisition и начинается entity extraction.
5. [`SECURITY_CONTROL_PLANE_RU.md`](SECURITY_CONTROL_PLANE_RU.md) — challenge/approval state machine, HMAC, Redis CAS, API scopes, audit и известные риски.
6. [`RAW_OBSERVATION_CONTRACT.md`](RAW_OBSERVATION_CONTRACT.md) — wire-контракт `RawObservationEnvelope` и artifact invariants.
7. [`INPUTS_OUTPUTS_RU.md`](INPUTS_OUTPUTS_RU.md) — полный каталог API, Redis, task payload, артефактов и сетевых входов/выходов.
8. [`OPERATIONS_RU.md`](OPERATIONS_RU.md) — понятная инструкция эксплуатации и разбор сбоев.
9. [`DEVOPS_DEPLOYMENT_RU.md`](DEVOPS_DEPLOYMENT_RU.md) — Compose, Kubernetes, Helm, secrets, storage, scaling, backup и rollout.
10. [`../TODO_RU.md`](../TODO_RU.md) — исполняемый backlog с фазами и критериями готовности.

## Источники и инструменты

- [`CIS_INTELLIGENCE_TECHNOLOGY_INVENTORY_RU.md`](CIS_INTELLIGENCE_TECHNOLOGY_INVENTORY_RU.md) — единый реестр
  технологий, репозиториев, региональных источников, статусов внедрения и приоритетов.
- [`TOOL_EVALUATION_CIS_ME.md`](TOOL_EVALUATION_CIS_ME.md) — решения build/adopt/quarantine для recon/OSINT-инструментов.
- [`country_targets/README.md`](country_targets/README.md) — индекс паспортов AF, AM, AZ, BY, GE, IR, KG, KZ, MD, TJ, UA и UZ.
- [`../tools/README.md`](../tools/README.md) — inventory pinned upstream trees, versions, licenses и network contracts.

## Какой файл считать истиной

При расхождении приоритет такой:

1. Pydantic-модели, policy и runtime code в `src/`;
2. deployment manifests и тесты;
3. точные contract/security-документы;
4. общий overview и runbook;
5. roadmap/TODO.

Наличие идеи в TODO не означает, что она уже работает. Если док обещает больше кода, это не «будущая
магия», а обычный баг документации.

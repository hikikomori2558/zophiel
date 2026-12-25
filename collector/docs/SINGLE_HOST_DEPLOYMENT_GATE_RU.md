# Gate single-host deployment

Этот runbook относится только к оркестратору на одном доверенном Debian-хосте. Proxy Core
остаётся на Pi; слой извлечения сущностей нельзя называть production-ready, пока
не закрыты его runtime-разрывы ниже.

## Обязательные gate-ы до `up`

1. `docker info` работает только у root или у отдельно утверждённого оператора.
   Добавление пользователя в `docker` group эквивалентно root-доступу и для
   штатного деплоя не требуется.
2. Debian видит Pi в том же tailnet; `tailscale ping TAILNET_PROXY_IP` успешен.
3. Management endpoint без токена отвечает `401`, forward proxy без auth — `407`.
4. `.env.production` принадлежит root и имеет mode `0600`; Redis, API,
   approval и два proxy secrets независимы.
5. `validate_production_env.py` отвергает шаблонные и повторно используемые секреты.
6. Внешняя Docker-сеть имеет фиксированные subnet `172.31.240.0/24`
   и bridge `br-intel-egress`, IPv6 выключен, а option
   `com.docker.network.bridge.enable_icc=false` запрещает прямое общение
   контейнеров в egress-сети. Native nftables guard разрешает с bridge
   или из его source subnet только TCP к `TAILNET_PROXY_IP:8080,8081` и
   только через `tailscale0`. Всё остальное отклоняется.
7. Внутренняя сеть имеет фиксированный bridge `br-intel-back`: трафик
   same-bridge разрешён, любой forward между backplane и другой сетью
   запрещён в обоих направлениях. Новые INPUT-соединения к хосту из
   обоих bridge запрещены; established/related ответы разрешены.
8. `DOCKER-USER` дублирует forward-политику через отдельные
   dispatch/egress chains, а `INPUT` — через host chain. Без успешного
   `check_egress_firewall.sh` я не запускаю workers.
9. `docker compose --env-file .env.production -f docker-compose.production.yml config --quiet`
   завершается без ошибок.
10. В `ACTIVE_SCAN_ALLOWED_*` находится только scope действующего grant; пустое
   значение fail-closed и безопасно.

## Почему одного `DOCKER-USER` недостаточно

Tailscale и Docker управляют собственными netfilter-цепочками. На конкретной версии
хоста цепочка Tailscale может вынести разрешающий verdict раньше перехода в
`DOCKER-USER`. Перестановка чужих цепочек ненадёжна: демон или пакетное обновление
создаст их заново.

Основной enforcement поэтому находится в отдельной таблице
`inet intelligence_egress_guard`. Обе base chain — `forward_guard` и `input_guard` —
работают на priority `-150` (`mangle`), раньше обычных filter chains с
priority `0`.

`forward_guard` сначала разрешает backplane same-bridge, затем отклоняет
backplane cross-network в обоих направлениях. Для egress основное
правило требует одновременно `iifname=br-intel-egress`, source subnet,
Proxy Core IP/ports и `oifname=tailscale0`; следующее правило отклоняет
всё остальное с bridge. Пара source-fallback allow/reject ловит пакеты
из `172.31.240.0/24`, даже если interface match по какой-то причине не
сработал. Это не расширяет allowlist: Proxy IP, ports и exact output
interface остаются теми же.

`input_guard` принимает от обоих project bridge только conntrack-состояния
`ESTABLISHED,RELATED`; новые соединения к host INPUT получают terminal reject.

Разрешающий verdict ранней base chain не отменяет более поздние Docker-проверки,
а reject является окончательным. `DOCKER-USER` первым правилом вызывает
`INTELLIGENCE-DISPATCH`, который разделяет backplane и egress. Второй рубеж
egress находится в `INTELLIGENCE-EGRESS`; host INPUT — в
`INTELLIGENCE-HOST-GUARD`. Установщик не очищает чужие цепочки и правила.

## Установка воспроизводимого egress guard

Скрипт конфигурируемый, но production-значения уже являются его безопасными
defaults. Он не перезапускает Docker и не печатает никакие secrets:

```bash
sudo sh deploy/scripts/install_egress_guard.sh \
  --subnet 172.31.240.0/24 \
  --proxy-ip TAILNET_PROXY_IP \
  --ports 8080,8081 \
  --network intelligence-egress \
  --bridge br-intel-egress \
  --backplane-bridge br-intel-back \
  --egress-interface tailscale0
```

Установщик делает следующее:

- до изменения сохраняет снимки `nft list ruleset`, `iptables-save`, Docker
  network inspect и прежние unit/config в
  `/var/lib/intelligence-egress-guard/backups/<UTC>-<PID>/`;
- ставит root-owned helper `/usr/local/sbin/intelligence-egress-guard` с mode
  `0750` и config `/etc/intelligence-egress-guard.conf` с mode `0600`, затем проверяет
  owner/group/mode;
- атомарной nft-транзакцией применяет ранние forward и input guards;
- создаёт отсутствующую сеть с фиксированным bridge либо fail-closed отказывается
  менять уже существующую несовместимую сеть; кроме subnet/bridge он требует
  `EnableIPv6=false` и `com.docker.network.bridge.enable_icc=false`;
- перестраивает только три принадлежащие проекту iptables chains и ставит
  exact jumps в `DOCKER-USER`/`INPUT`, не очищая чужие правила;
- ставит `intelligence-egress-guard.service`, который загружается после штатного
  `nftables.service` (если он включён), но до сети и Docker, чтобы поздний reload
  системного ruleset не затёр guard при загрузке;
- добавляет root-owned Docker drop-in с `ExecStartPost`, поэтому после каждого
  старта/рестарта Docker `DOCKER-USER` строится заново. Ошибка post-hook делает
  запуск Docker неуспешным, а native guard к этому моменту уже активен.

Если `intelligence-egress` существовала без fixed bridge или без exact
`com.docker.network.bridge.enable_icc=false`, установщик специально
завершится ошибкой. Я сначала останавливаю подключённые к ней контейнеры, проверяю
`docker network inspect intelligence-egress`, удаляю только эту пустую сеть и
повторяю установку. Автоматически пересоздавать занятую сеть опасно.

Проверка после установки:

```bash
sudo sh deploy/scripts/check_egress_firewall.sh \
  172.31.240.0/24 TAILNET_PROXY_IP \
  intelligence-egress br-intel-egress 8080,8081 \
  br-intel-back tailscale0

sudo nft -nn list chain inet intelligence_egress_guard forward_guard
sudo nft -nn list chain inet intelligence_egress_guard input_guard
sudo iptables -w 5 -S DOCKER-USER
sudo iptables -w 5 -S INTELLIGENCE-DISPATCH
sudo iptables -w 5 -S INTELLIGENCE-EGRESS
sudo iptables -w 5 -S INTELLIGENCE-HOST-GUARD
systemctl status intelligence-egress-guard.service --no-pager
systemctl cat docker.service
```

`check_egress_firewall.sh` — read-only gate. Он проверяет host route к Proxy Core
через exact `tailscale0`, subnet, bridge, ICC/IPv6, priority и все native
forward/input-правила, а также exact состав и порядок трёх iptables
chains и их jumps. Положительный TCP probe к Proxy Core не заменяет этот
структурный gate.

После обновления Docker я повторяю check. Для controlled проверки persistence
сначала убеждаюсь, что остальные контейнеры допускают краткий перерыв, затем
перезапускаю Docker из второй SSH/console-сессии и снова выполняю read-only gate.
Штатный boot ordering учитывает `nftables.service`, но ручной `flush ruleset` или
reload nftables во время работы является отдельным административным изменением.
После него я немедленно выполняю
`sudo systemctl reload intelligence-egress-guard.service`, затем
`sudo /usr/local/sbin/intelligence-egress-guard apply-docker` и read-only check; до
успешного результата workers остаются остановленными.

## Запуск оркестратора

```bash
install -m 600 .env.production.example .env.production
# Оператор вносит secrets локально; в shell history их не печатает.
python3 deploy/scripts/validate_production_env.py .env.production

sudo sh deploy/scripts/check_egress_firewall.sh \
  172.31.240.0/24 TAILNET_PROXY_IP \
  intelligence-egress br-intel-egress 8080,8081 \
  br-intel-back tailscale0

docker compose --env-file .env.production -f docker-compose.production.yml config --quiet
docker compose --env-file .env.production -f docker-compose.production.yml build --pull
docker compose --env-file .env.production -f docker-compose.production.yml up -d
docker compose --env-file .env.production -f docker-compose.production.yml ps
```

Принципиальные проверки:

```bash
curl --fail --silent http://127.0.0.1:8090/healthz
curl --fail --silent http://127.0.0.1:8090/readyz
docker compose --env-file .env.production -f docker-compose.production.yml logs --tail=200
```

`/readyz` нужно проверять не только по HTTP status, но и по JSON `ok=true`.
Наружу публикуется только control API на loopback; Redis и worker health ports не
публикуются.

Пока слой извлечения сущностей не имеет долговечного consumer-а, я не отправляю
рабочие задания. Output stream ограничен `REDIS_OUTPUT_MAXLEN`, но trim — это
аварийный предохранитель, а не замена backpressure и downstream consumer.

## Откат приложения

Перед rollout я сохраняю release bundle и image tag. Откат приложения не трогает
Redis/AOF, артефакты или firewall:

```bash
ORCHESTRATOR_IMAGE_TAG=<previous-tag> \
  docker compose --env-file .env.production -f docker-compose.production.yml up -d --no-build
```

## Откат egress guard

Это отдельная аварийная операция: после неё worker, если его оставить запущенным,
получит неограниченный egress. Поэтому сначала я останавливаю worker-пулы и
проверяю это через `docker ps`. Затем из console/второй SSH-сессии выполняю:

```bash
sudo sh deploy/scripts/install_egress_guard.sh \
  --uninstall --confirm-unprotected-egress
```

Команда перед откатом делает ещё один backup, удаляет только таблицу
`inet intelligence_egress_guard`, exact jumps и chains `INTELLIGENCE-DISPATCH`,
`INTELLIGENCE-EGRESS`, `INTELLIGENCE-HOST-GUARD`, unit, drop-in и config. Ни
`DOCKER-USER`, ни `INPUT` целиком не очищаются. Docker network по умолчанию
остаётся. Пустую сеть можно удалить
явно:

```bash
sudo sh deploy/scripts/install_egress_guard.sh \
  --uninstall --confirm-unprotected-egress --remove-network
```

Текстовые snapshots полного firewall предназначены для расследования и ручного
аварийного восстановления. Установщик намеренно не делает автоматический
`flush ruleset`/`iptables-restore`: такой «откат» затрёт правила VPN, Docker и
других сервисов, появившиеся после snapshot. Возврат к прежней версии самого
guard выполняется установкой прежних helper/config из конкретного backup и
повторным `systemctl daemon-reload`; после этого запускаются `apply-native`,
`apply-docker` и read-only check.

## Почему entity-layer пока не получает production rollout

- `create_app()` создаёт in-memory service/store и не прочитывает `POSTGRES_DSN`, `REDIS_URL`,
  `NEO4J_URI`;
- нет process entrypoint для `RedisRawObservationBridge`, `AsyncOntologyWorker` и outbox
  projector;
- Docker image ставит только `[api]`, а не Redis/PostgreSQL runtime dependencies;
- `config/raw_observation_mappings.yaml` содержит `mappings: []`, поэтому честный
  projector будет карантинить 100% observations;
- object/fact graph ещё не имеет полной tenant partitioning.

До закрытия этих пунктов разрешён только изолированный dry-run API без production data
и без публичного ingress. Это не заменяет слой извлечения сущностей.

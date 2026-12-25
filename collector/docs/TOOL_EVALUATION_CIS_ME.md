# Инструменты для СНГ и Ближнего Востока

Проверено: 2026-07-14. Этот документ дополняет `tools/tools.lock.json` и
объясняет архитектурную роль инструментов, а не только факт наличия исходников.

## Итоговый выбор

| Задача | Инструмент | Решение |
| --- | --- | --- |
| Точный официальный JSON/CSV/XML endpoint | Встроенный `regional_source` | Основной путь: меньше supply-chain поверхности, exact endpoint/query allowlist, строгий TLS, bounded artifact. |
| CKAN catalog/API | [`ckan/ckanapi`](https://github.com/ckan/ckanapi) | Использовать для dedicated bulk job после проверки конкретного CKAN; для одного `package_show` встроенного worker-а достаточно. Не разрешать `--insecure`, write actions и произвольный remote. |
| OCDS закупки | [`open-contracting/kingfisher-collect`](https://github.com/open-contracting/kingfisher-collect) | Лучший кандидат для отдельного acquisition job после подтверждения feed. Его диск/JSON output становится raw artifact. |
| OCDS preprocessing | [`open-contracting/kingfisher-process`](https://github.com/open-contracting/kingfisher-process) | Не acquisition worker. Размещать в downstream staging/entity layer: он хранит и предварительно обрабатывает OCDS. |
| Сложный разрешённый HTML crawl | [`scrapy/scrapy`](https://github.com/scrapy/scrapy) | Framework для source-specific adapter, не универсальный «обходчик». Endpoint, depth, pagination, robots, rate и fields задаются версионированным профилем. |
| Публичные Telegram-каналы | [`Telethon`](https://codeberg.org/Lonami/Telethon) | Только отдельный `source_only` connector с разрешёнными public channel IDs и secret session. GitHub mirror объявил переезд на Codeberg. Участники, телефоны, приватные чаты и account rotation исключены. |
| Санкции/финансовые сущности | [`opensanctions/followthemoney`](https://github.com/opensanctions/followthemoney), [`rigour`](https://github.com/opensanctions/rigour) | Кандидаты исключительно для слоя извлечения сущностей. Они валидируют/нормализуют и потому не должны импортироваться worker-ами. Существующая ontology остаётся source of truth; FTM сначала сравнивается через adapter/benchmark. |
| Network recon read model | [IVRE](https://github.com/ivre/ivre) | Опциональный query-only read model. Не нормализатор и не промежуточная БД обязательного ingestion path. |

## Уже смонтированные recon/OSINT инструменты

Точные commits, лицензии и network policy находятся в
`tools/tools.lock.json`. Исходники закреплены в `tools/<name>`, образы — в
`docker/tools`, worker profiles — в `docker-compose.tools.yml`.

| Группа | Инструменты | Граница применения |
| --- | --- | --- |
| Raw network discovery | Masscan, ZMap | Только явно авторизованные CIDR, Linux host, NET_RAW, block/exclude list; HTTP proxy неприменим. |
| Service acquisition | ZGrab2 | Прямой TCP; задача создаётся из разрешённого service observation, не из произвольного адреса. |
| Domain/recon orchestrators | BBOT, Amass, Nuclei, Nettacker, SpiderFoot | Opt-in профили; mixed/DNS/raw egress отмечен честно, target authorization обязателен. |
| Username OSINT | Maigret, Sherlock | Restricted results, HTTP proxy, purpose-bound target; совпадение username не является identity merge. |
| Operational index | IVRE | Только чтение предварительно наполненной внешней БД. |

## Почему не один «супер-воркер»

API, bulk archives, stateful forms, браузерные страницы, Telegram и raw network
scanners имеют разные модели авторизации, cursor, retry, storage и egress. Один
универсальный воркер неизбежно даст задаче возможность подменять URL/аргументы и
смешает транспортную обработку с нормализацией. Поэтому общий worker допускается
только для декларативных GET-профилей; POST/GraphQL, bulk, browser, Telegram и
OCDS получают отдельные adapters.

## CAPTCHA

Scrapy/браузер не превращаются в сервис автоматического разгадывания CAPTCHA.
Все adapters используют единый parking protocol: challenge evidence, сохранение
непрозрачной разрешённой sticky session, операторское подтверждение и resume.
Если условия источника не разрешают продолжение, профиль остаётся `manual` или
`quarantined`.

## Supply-chain gate для нового инструмента

Перед добавлением worker-а обязательны:

1. canonical upstream, точный commit/tag, license и SBOM;
2. source-specific network map и proxy truthfulness;
3. запрет shell, updater, arbitrary config/URL/argv;
4. non-root/read-only image, ресурсы, deadline и cancellation;
5. fixture-тест source-native output и RawObservation provenance;
6. explicit target authorization и sensitivity/retention;
7. отсутствие semantic normalization в adapter-е.


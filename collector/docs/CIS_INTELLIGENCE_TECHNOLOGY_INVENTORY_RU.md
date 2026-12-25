# Единый реестр технологий и источников CIS Intelligence

Дата аудита: **2026-07-15**.

Дополнение по продуктовому референсу CVEG/AI-CVEG и пути к управлению через
единый интерфейс: **2026-07-17**.

Область: оркестратор `scraper_orchestration` и слой `ontology_engine` / «извлечение сущностей».

Цель: свести в один каталог все упомянутые в пяти исходных документах технологии,
репозитории, сервисы и URL, а затем отделить фактически внедрённое от идей,
непроверенных гипотез и недопустимых по умолчанию источников.

## 1. Источники аудита

| ID | Документ |
| --- | --- |
| D1 | `~/глубокий разбор инструментарии сбора данных снг.md` |
| D2 | `~/доп факторы СНГ рынка и обзор Телеграмм как важного источника и шины данных.md` |
| D3 | `~/Системный сбор информации в СНГ-секторе.md` |
| D4 | `~/специфичные снг источники.md` |
| D5 | `~/теханализ инструментов и специфики СНГ сектора сбора и анализа информации.md` |
| R1 | Пользовательское описание референса CVEG/AI-CVEG, переданное 2026-07-17; вторичный пересказ без раскрытых первичных ссылок `[1]`–`[21]`. |

Я перечитал все пять файлов, проверил фактический состав двух репозиториев и отдельно
проверил канонические страницы ключевых Git-проектов. Это не полный юридический аудит
каждого портала: правила доступа, API-контракты и лицензии dataset-ов должны
фиксироваться в source profile перед активацией.

## 2. Как я определяю статус

### 2.1. Статус внедрения

| Код | Значение |
| --- | --- |
| **RUN** | Есть адаптер, deployment-описание и тесты. Это всё ещё не доказывает, что production rollout выполнен. |
| **PARTIAL** | Реализована часть механизма или есть generic adapter, но нет полного source-specific пути. |
| **CATALOG** | Источник описан в каталоге, но не исполняется. |
| **VENDORED** | Upstream скачан и зафиксирован в `tools/`, но это не означает наличие worker-а. |
| **QUARANTINE** | Исходник или идея доступны для аудита, но production execution запрещён. |
| **ABSENT** | Кода, зависимости, source profile и deployment-а нет. |

### 2.2. Качество ссылки

| Код | Значение |
| --- | --- |
| **LIVE** | Каноническая upstream-страница открылась 2026-07-15. |
| **DOC** | URL есть в исходном документе или локальном source catalog; живой endpoint в рамках этого аудита не вызывался. |
| **EXAMPLE** | Endpoint взят из демонстрационного кода; он не является спецификацией. |
| **UNVERIFIED** | Google-wrapper, голый домен или URL, который не удалось независимо подтвердить. |
| **MISSING** | В исходнике нет URL. |

## 3. Вывод для руководителя

На уровне code/contracts система уже не похожа на набор скриптов: есть fail-closed admission, parser-specific Redis Streams,
target authorization, bounded artifacts, challenge parking, одноразовые approval lease, provenance,
source-native `RawObservation` и типизированный downstream. Сильная сторона — контроль
исполнения и широкий recon-стек. Слабая — мало доведённых до production source-specific
коннекторов и пока закрытый маппинг в entity-слое.

Фактические цифры на дату аудита:

- 21 pinned upstream-дерево в `tools/`;
- 18 из них имеют Dockerfile, worker profile и parser adapter;
- 20 parser types в registry, если добавить `regional_source` и browser `company_profile`;
- 51 regional source profile для AF, AM, AZ, BY, GE, IR, KG, KZ, MD, TJ, UA и UZ;
- из них 5 `active`, 12 `manual`, 31 `source_only`, 3 `quarantined`;
- в `raw_observation_mappings.yaml` сейчас `mappings: []`;
- все 5 активных acquisition-источников отдельно помечены downstream как ожидающие
  schema/fixture/privacy review.

Следовательно, фраза «Украина/Казахстан подключены» пока была бы неточной. Корректно:
«профили и часть acquisition готовы; сквозная проекция в сущности ещё закрыта».

Live rollout на 2026-07-17 имеет статус `DEPLOYED_CONTROL_ONLY`: подтверждены
Redis, loopback-only Control API и egress baseline, но acquisition
workers/scheduler, Entity runtime, Web UI, Oracle и graph explorer не
развёрнуты. Пять профилей со статусом `active` ниже означают только
`acquisition_status=active`; до mappings и golden replay их
`projection_status=NOT_READY/QUARANTINED`. Полноценного пользовательского
продукта и управления через интерфейс пока нет.

## 4. Профессиональная intelligence-доктрина

Наличие допусков и лицензий я учитываю, но система не должна хранить «веру в допуск»
в голове оператора. Каждое действие должно быть связано с tenant, проектом, кейсом,
договором/RoE, purpose, юрисдикцией, сроком, лимитом, актором и неизменяемым аудитом.

### 4.1. Классы источников

| Класс | Пример | Режим |
| --- | --- | --- |
| `official_open` | Официальный API, open-data feed, публичный дамп | Автоматизация после source review, с лимитами и provenance. |
| `licensed_commercial` | YouControl, Opendatabot, OpenCorporates, платный реестр | Entitlement, SecretRef, quota ledger, reuse/export policy и аудит каждого запроса. |
| `authorized_private` | Закрытый чат, кабинет, договорный API | Именная учётка, сессия, purpose, approval и минимизация. |
| `lawfully_acquired_archive` | Договорно полученный архив, eDiscovery, DFIR evidence | Chain of custody, hash manifest, legal hold, restricted enclave и запрет незаявленного reuse. |
| `public_web` | Публичная web-страница или Telegram-канал | Terms/robots/rate review, content rights, retention и privacy classification. |
| `untrusted_or_illicit` | Доксинг-бот, базар учёток, пароли из слива, непроверенный backend | Deny/quarantine по умолчанию. Допустим только как отдельный forensic case с явным правовым основанием. |

То есть профессиональный подход не делает вид, что breach-derived evidence никогда не встречается.
Он отличает законно полученное доказательство от школьного «пробива»: у первого есть
мандат, provenance, chain of custody, ограничение цели, аудит и процедура удаления; у второго — нет.

## 5. Архитектурная граница

```text
official/licensed/authorized source
  -> source-specific acquisition adapter
  -> immutable RawObservation + bounded artifacts + provenance
  -> mapping/policy gate
  -> cleaning / extraction / OCR / transliteration
  -> entity resolution / temporal facts / confidence
  -> governed fact store / graph / analyst workbench
```

Я не переношу в worker-ы:

- транслитерацию и исправление ФИО;
- матчинг Fellegi–Sunter и веса phone/email/ID;
- объединение людей, компаний и связей;
- семантическую нормализацию RTF/OCR/JSON;
- «истинные» выводы из regex, OCR или графов общения.

Worker может декодировать transport container, валидировать формат и сохранить raw artifact. Значение
и связи появляются downstream.

## 6. Репозитории и готовые инструменты из D1–D5

| Инструмент | Canonical URL | Роль из документов | Качество URL | Текущий статус | Решение |
| --- | --- | --- | --- | --- | --- |
| Groupint | [OSINT-for-Ukraine/groupint](https://github.com/OSINT-for-Ukraine/groupint) | Telegram group graph / «who talks to whom» | LIVE | ABSENT | Кандидат для отдельного analyst service, не библиотека worker-а. Нужны AGPL review, public/authorized chat policy и Neo4j boundary. |
| tg-archiver | [osintukraine/tg-archiver](https://github.com/osintukraine/tg-archiver) | Архив Telegram с media/backfill/Next.js | LIVE | ABSENT | Рассматривать как source-specific archival service; не смешивать с entity layer. |
| NCANode | [ncanode-kz/NCANode](https://github.com/ncanode-kz/NCANode) | Подпись XML/CMS/SOAP для казахстанской ЭЦП/SmartBridge | LIVE; старый owner redirect | ABSENT | Adopt только как изолированный signer с HSM/Vault/secret mount; P12 не передавать в task. |
| OSINT-Tools-Armenia | [paulpogoda/OSINT-Tools-Armenia](https://github.com/paulpogoda/OSINT-Tools-Armenia) | Каталог армянских ресурсов | LIVE | ABSENT | Research input, не executable dependency. Каждую ссылку проверять отдельно. |
| Russian-Transliterator | [ashenm/russian-transliterator](https://github.com/ashenm/russian-transliterator) | Варианты кириллица↔латиница | UNVERIFIED | ABSENT | Сначала license/activity/API audit; место — entity layer alias generation. |
| FuzzyRussian | [andrey-orst/fuzzy-russian](https://github.com/andrey-orst/fuzzy-russian) | Fuzzy matching русскоязычных строк | UNVERIFIED | ABSENT | Сравнить с уже работающим resolution engine; не добавлять без benchmark. |
| Telethon | [Lonami/Telethon](https://codeberg.org/Lonami/Telethon) | Python MTProto client | LIVE; D2 ссылается на старый GitHub | CATALOG | Принят как кандидат `source_only`, но connector не написан. Только pinned account, FLOOD_WAIT и allowlisted channels. |
| Telegram Tracker | [Datalab-FHNW/telegram-tracker](https://github.com/Datalab-FHNW/telegram-tracker) | Мониторинг каналов и графы пересылок | UNVERIFIED | ABSENT | Повторно найти/verify upstream; затем сравнить с Groupint/tg-archiver. |
| mcp-egrul | [atomno-mcp/mcp-egrul](https://github.com/atomno-mcp/mcp-egrul) | MCP по open-data ЕГРЮЛ/ЕГРИП | LIVE | ABSENT | После license/source audit сравнить с batch ingestion; MCP не давать прямо агенту. |
| mcp-fns-check | [atomno-mcp/mcp-fns-check](https://github.com/atomno-mcp/mcp-fns-check) | Due diligence: ФНС/ЕФРСБ/КАД/ФССП | LIVE | ABSENT | Нужен source-by-source entitlement и output validation; не включать как «суперкомбайн». |
| mcp-sudact | [atomno-mcp/mcp-sudact](https://github.com/atomno-mcp/mcp-sudact) | Full-text судебных решений | LIVE | ABSENT | Нужны licensed access, purpose, PII controls и source-document citation. |
| OSINT-Tools-Belarus | [int-sector/OSINT-Tools-Belarus](https://github.com/int-sector/OSINT-Tools-Belarus) | Каталог BY-источников | LIVE; в D3/D5 был Google-wrapper | ABSENT | Research input; не считать все указанные реестры законными автоматически. |
| OSINT-for-countries-V2.0 | [paulpogoda/OSINT-for-countries-V2.0](https://github.com/paulpogoda/OSINT-for-countries-V2.0) | Межстрановый каталог | LIVE | ABSENT | Использовать для discovery, а не как поставщика данных. |
| osint-mcp-server | [osintukraine/osint-mcp-server](https://github.com/osintukraine/osint-mcp-server) | MCP к OsintUkraine platform | LIVE; в D3/D5 был Google-wrapper | ABSENT | Нужны договор, method allowlist, mTLS и schema gate. |
| egrul_fts_api | [PrudyvusP/egrul_fts_api](https://github.com/PrudyvusP/egrul_fts_api) | Self-hosted поиск по XML ЕГРЮЛ | LIVE | ABSENT | Хороший batch/read-service кандидат; нужны benchmark, freshness и schema/provenance review. |
| fssp | [TalismanFR/fssp](https://github.com/TalismanFR/fssp) | Go client к API ФССП | LIVE | ABSENT | Маленькая beta-библиотека; предпочти прямой typed adapter по актуальной official spec. |
| YaSeekerUltra | [OSINT-mindset/YaSeekerUltra](https://github.com/OSINT-mindset/YaSeekerUltra) | Корреляция Yandex account traces | LIVE | ABSENT | QUARANTINE до method/ToS/privacy audit; эвристику не считать identity evidence. |
| ru-egrul | [alephcommons/ru-egrul](https://github.com/alephcommons/ru-egrul) | XML ФНС → Follow-the-Money | LIVE | ABSENT | Сильный кандидат для isolated bulk job; FtM-трансформацию держать downstream. |
| OSINT-Tools-Kazakhstan | [paulpogoda/OSINT-Tools-Kazakhstan](https://github.com/paulpogoda/OSINT-Tools-Kazakhstan) | Каталог KZ-ресурсов/CSE | LIVE | ABSENT | Research only; текущие KZ profiles уже полезнее как machine contract. |
| OSINT-Tools-Tajikistan | [paulpogoda/OSINT-Tools-Tajikistan](https://github.com/paulpogoda/OSINT-Tools-Tajikistan) | Каталог TJ open data | LIVE | ABSENT | Источник discovery; каждый dataset требует provenance/license. |
| EasyOCR | [JaidedAI/EasyOCR](https://github.com/JaidedAI/EasyOCR) | OCR арабской вязи/английского | LIVE; URL добавлен при аудите | ABSENT | Кандидат downstream evidence extraction. `ur` не доказывает поддержку пушту; нужен corpus benchmark. |

Отдельно: `OSINT-Tools-*` — это каталоги ссылок, а не parser packages. Их не надо «монтировать»
в worker-ы. Их надо использовать как research backlog для source registry.

## 7. Технологии, протоколы, форматы и алгоритмы из D1–D5

| Группа | Упомянуто | Что уже есть | Чего нет / граница |
| --- | --- | --- | --- |
| Workflow orchestration | Prefect, Apache Airflow, custom Python/Go workers | Есть собственный Python scheduler/worker runtime на Redis Streams | Prefect/Airflow/Go runtime нет и без новой потребности не нужен. |
| Application/runtime | Python, Java, Next.js, Docker | Python, Docker/Compose/Kubernetes/Helm реализованы | Java signer и Next.js Telegram UI отсутствуют. |
| HTTP clients | `aiohttp`, `httpx`, `requests`, `asyncio` | `aiohttp` и `asyncio` используются; strict TLS, bounded body, one-hop redirect allowlist есть в regional worker | `httpx`/`requests` не нужны ради дублирования; source-specific clients ещё не написаны. |
| API/protocols | HTTP(S), REST, SOAP, JSON-RPC, MCP, MTProto | HTTP(S)/REST-like JSON acquisition есть | SOAP signer, MCP gateway и MTProto connector отсутствуют. MCP должен быть sandboxed adapter, а не trusted control plane. |
| Queues/state | Redis tasks, session pool, leases, poll/meta-worker | Streams, consumer groups, retry/DLQ, frontier, dedupe, reclaim, approval CAS есть | Generic durable `init → pending → status → result` source workflow ещё не выделен; session secrets в Redis класть нельзя. |
| Storage | PostgreSQL, ClickHouse, Elasticsearch/Elastic, Neo4j, object/S3 storage | Redis в acquisition; local/S3 artifacts; PostgreSQL/Neo4j ports, fact store и graph в entity repo | ClickHouse и Elasticsearch нет. Внедрять только после workload benchmark, не как «склад всего». |
| Browser automation | Playwright, Selenium, headless browser, browser emulation | Camoufox browser worker и proxy integration есть | Нет versioned BrowserProfile/profile broker/sticky session broker; не нужна anti-detect рандомизация. |
| CAPTCHA/WAF | Cloudflare, StormWall, Yandex SmartCaptcha, GeeTest, reCAPTCHA, RuCaptcha, 2Captcha, CapMonster | Challenge detection, bounded evidence, parking, operator request/approval/resume есть | Solver provider registry нет. Прямой `_solve_and_retry()` из D5 несовместим с архитектурой. |
| Egress | Geo-fencing, Geo-Routing, proxy pools, Bright Data, Proxy-Seller, DigitalOcean/Hetzner ASN | Proxy Core, allowlisted proxy URL и private-egress Helm overlay есть | Нет jurisdiction-aware route broker/capacity pool. Выбор по TLD или смена IP после 403 недопустимы. |
| Trust/crypto | TLS/SSL, custom CA, `ca-certificates`, `curl`, `update-ca-certificates`, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, RSA, ГОСТ, PKCS#12, Base64, ЭЦП | TLS verification не отключается; redirect host policy есть | Нет per-source trust bundle, signer/HSM и mTLS secret broker. `curl -k` для bootstrap CA запрещён; «ГОСТ 3729» из D1 требует исправления по official spec. |
| Source formats | JSON, XML, SOAP XML, CSV, XLSX, ZIP, JSONL, RTF | JSON/CSV decode и raw artifact capture есть | Нет hardened XML/XLSX/ZIP/RTF bulk pipeline: нужны XXE, zip-bomb, path traversal, formula injection, encoding и parser sandbox controls. |
| RTF/NLP | `striprtf`, regex verdict/fine extraction | Generic pattern/NER/extraction в entity repo есть | `striprtf` нет; `errors="ignore"` для судебного текста недопустим, regex даёт claim с confidence, а не вердикт. |
| OCR | EasyOCR, Dari/Pashto/Persian/English, OCR confidence | Evidence fragments и OCR placeholders в entity repo есть | Реального OCR backend и language benchmark нет. |
| GEOINT | Sentinel-2, Sentinel Hub, Google Earth Engine, AOI/polygon, SWIR, change detection | GeoExtractor/Observation/PostGIS contract в entity repo есть | Imagery collector, raster store и calibrated change model отсутствуют. Порог `0.15` из D1 не валидирован. |
| Identity validation | ИИН/БИН checksum mod 11, ИНН, УНП, РНОКПП, СНИЛС, passport | В entity repo есть нормализатор/валидатор ИНН; source-native IDs сохраняются | KZ checksum и другие country validators не подтверждены official test vectors. Checksum не доказывает существование субъекта. |
| Entity resolution | Levenshtein, transliteration (ГОСТ/ИКАО/passport), fuzzy matching, Fellegi–Sunter, phone/email/FIO+DOB weights | Fuzzy, probabilistic Fellegi–Sunter, ensemble, blocking, active learning, review queue и reversible resolution есть | Russian-specific alias library нет. Веса `0.95/0.8/1.0` из доков не калиброваны и не должны попасть в production как константы. |
| Graph/analytics | Neo4j, Maltego transforms, Follow-the-Money, graph of forwards/interactions, CSE | Neo4j ports, relationship resolution, GraphRAG/evidence в entity repo | Maltego transforms/FtM adapter/Telegram graph нет. Граф должен хранить evidence/confidence, а не только edge. |
| Internal contracts | `ScrapeTask`, `ScrapedRecord`, `PendingRecord`, `BaseScraperWorker`, `ToolExecutionError`, `RawObservation` | Реальные strict `ScrapeTask`, `ScrapedRecord`, `RawObservationEnvelope`, worker runtime есть | `PendingRecord` и pseudo-imports из D3/D4 не совпадают с реальным API; код из доков нельзя копировать буквально. |

Отдельные имена без точного URL в исходниках: ZoomInfo, YouControl, Adata, PK, Kompra,
Kartoteka, Legion, Bicotender, Internews Tajikistan, Sentinel Hub, Google Earth Engine, Pajhwok Afghan News,
OCCRP Aleph, OpenCorporates, Maltego, Molfar/OSINT Flow, Bright Data, Proxy-Seller, 2Captcha и CapMonster.
Я не домысливаю для них API URL: добавлять нужно ссылку из договора или official documentation.
KibOrg и OSINT Пчілка в D5 — названия групп, а не технологии или доказательства качества инструмента.

## 8. Порталы, API и datasets из D1–D5

### 8.1. Украина

| Источник | URL из дока/каталога | Статус в проекте | Замечание |
| --- | --- | --- | --- |
| E-Data / Spending | [spending.gov.ua](https://spending.gov.ua/new/); example API [`/api/v2/disb/payer`](https://api.spending.gov.ua/api/v2/disb/payer) | CATALOG: `ua_spending_edata` | Homepage проверен, но endpoint/params/pagination/license ещё не закреплены. |
| ЕДРСР / court dumps | [reyestr.court.gov.ua](https://reyestr.court.gov.ua/), [official open-data page](https://dsa.court.gov.ua/dsa/inshe/oddata/7636/) | CATALOG: `ua_court_open_dumps` | Приоритет — official dump, а не Cloudflare/browser path. RTF parser не написан. |
| data.gov.ua | [portal](https://data.gov.ua/), [CKAN `package_show`](https://data.gov.ua/api/3/action/package_show) | RUN: `ua_data_gov_dataset_metadata` | Активен metadata lookup, но downstream mapping карантинен. |
| Prozorro | [open procurement](https://prozorro.gov.ua/openprocurement), [tender feed](https://public-api.prozorro.gov.ua/api/2.5/tenders) | RUN: `ua_prozorro_tender_feed` | Acquisition profile активен; Tender/Organization/Contract schemas/fixtures ещё не открыты. |
| НАЗК declarations | [public API](https://public.nazk.gov.ua/public_api), [documents list](https://public-api.nazk.gov.ua/v2/documents/list) | RUN: `ua_nazk_declarations` | Acquisition активен; нужны PublicOfficial/Document model и privacy policy. |
| Судебная власть | [court.gov.ua](https://court.gov.ua/) | Частично через `ua_court_open_dumps` | Не подменять страницу точным API. |
| Минюст, реестр должников | [erb.minjust.gov.ua](https://erb.minjust.gov.ua/) | MANUAL: `ua_minjust_debtors` | Персональные данны и interactive access. |
| YouControl API | URL в D5 не указан | ABSENT | Только contract/entitlement integration. |
| Opendatabot API | EXAMPLE: `https://opendatabot.ua/api/v3/company/{id}` | ABSENT | Не кодировать до сверки с official docs и договором. |
| Clarity Project | [clarity-project.info](https://clarity-project.info/) | ABSENT | Нужно проверить API/export/license. |
| Declarations.com.ua / Bihus.Info | [declarations.com.ua](https://declarations.com.ua/) | ABSENT | В D5 ссылка была Google-wrapper; не смешивать с официальным НАЗК API. |
| ДРОМ / реестр залогов движимого имущества | URL в D5 не указан | ABSENT / UNVERIFIED | Название и юрисдикцию нужно сверить с первичным источником. |

### 8.2. Казахстан

| Источник | URL | Статус в проекте | Замечание |
| --- | --- | --- | --- |
| Open Data legal entities | [dataset](https://data.egov.kz/datasets/view?index=gbd_ul), [API v4](https://data.egov.kz/api/v4/gbd_ul/v1) | RUN: `kz_legal_entities_open_data` | API-key profile активен; downstream Company/Person split и fixture ещё не утверждены. |
| SmartBridge | [sb.egov.kz](https://sb.egov.kz/) | CATALOG: `kz_smart_bridge_integrations` | Нужны конкретный договор, метод, signer и key custody. |
| КГД API catalog | [portal.kgd.gov.kz](https://portal.kgd.gov.kz/ru/pages/api-services) | CATALOG: `kz_tax_api_catalog` | Путь `/snr` из D1 не считать endpoint без проверки. |
| Госзакупки OWS v3 | [developer page](https://goszakup.gov.kz/ru/developer/ows_v3) | CATALOG: `kz_public_procurement_ows_v3` | Нужен dedicated POST/GraphQL adapter с bearer SecretRef. |
| Torelik / Судебный кабинет | [office.sud.kz](https://office.sud.kz/) | MANUAL: `kz_judiciary_torelik` | Interactive/sensitive; до official interface остаётся operator path. |
| eLicense | [elicense.kz](https://elicense.kz/) | ABSENT | Предпочти SmartBridge/official API, не web emulation. |
| stats.gov.kz juridical | EXAMPLE: `https://stats.gov.kz/api/juridical/by/bin/?bin=...` | ABSENT | Примерный endpoint не считать открытым contract. |
| Adata / PK / Kompra | URL в D5 не даны | ABSENT | Коммерческие entitlement adapters, не generic scraping. |
| `@ShtrafKZBot` / Aster dealer API | Telegram handle / URL не дан | QUARANTINE | Недокументированную эмуляцию и backend access не включать. |

### 8.3. Армения, Таджикистан и Беларусь

| Страна | Источник / URL | Статус в проекте | Замечание |
| --- | --- | --- | --- |
| AM | Datalex: [datalex.am](https://datalex.am/) | MANUAL: `am_datalex_judiciary` | CAPTCHA/interactive; нет official machine interface. |
| AM | E-Register: [e-register.am](https://www.e-register.am/) | CATALOG: `am_e_register_legal_entities` | Example `/api/v1/company/{id}` не подтверждён. |
| AM | Cadastre: [cadastre.am](https://www.cadastre.am/en/provide-information) | CATALOG: `am_cadastre_information` | Authorized/paid flow требует отдельного entitlement. |
| AM | Procurement: [procurement.am](https://procurement.am/en/); D1 также называет `tender.am`, `gnumner.am` | CATALOG: `am_public_procurement` | Канонический feed/API ещё не закреплён. |
| AM | Voters Registry: [voters.am](https://www.voters.am/) | ABSENT / restricted candidate | Публичность не равна разрешению на bulk copy адресов/дат рождения. |
| AM | VIN databases (URL: MISSING) | QUARANTINE | Не указаны owner, URL и правовой режим. |
| TJ | Taxpayer registry: [registry.andoz.tj](https://registry.andoz.tj/physical.aspx?lang=ru) | CATALOG: `tj_taxpayer_registry` | Stateful/auth flow ещё не реализован. |
| TJ | Public procurement: [portal.zakupki.gov.tj](https://portal.zakupki.gov.tj/en/searchanno) | CATALOG: `tj_public_procurement` | Нужен verified machine feed. |
| TJ | NWIS TJ (URL: MISSING) | ABSENT | Нет точного official portal/dataset license. |
| TJ | Internews Open Data / Bicotender (URL: MISSING) | ABSENT | Нужны exact dataset, mirror, hash, owner и license. |
| TJ | Industrial licenses: [tajikistan.gov.tj](https://www.tajikistan.gov.tj/) | QUARANTINE: `tj_industrial_license_inventory` | Homepage не является dataset. |
| BY | EGR: [egr.gov.by](https://egr.gov.by/) | MANUAL: `by_egr_legal_entities` | Interactive access; нет machine contract. |
| BY | Bankruptcy: [bankrot.gov.by](https://bankrot.gov.by/) | CATALOG: `by_bankruptcy_registry` | Источник описан, endpoint нет. |
| BY | Tax business partners: [nalog.gov.by](https://nalog.gov.by/reference/businnes_partners/) | CATALOG: `by_tax_business_partners` | Нужен dataset/API contract. |
| BY | Public procurement: [goszakupki.by](https://goszakupki.by/) | MANUAL: `by_public_procurement` | Interactive/terms review. |
| BY | Kartoteka.by / Legion.by (URL: MISSING) | ABSENT | Коммерческие сервисы; нужны API договоры. |

### 8.4. Россия

| Источник | URL | Статус в проекте | Замечание |
| --- | --- | --- | --- |
| ФНС / ЕГРЮЛ/ЕГРИП | [egrul.nalog.ru](https://egrul.nalog.ru/) | ABSENT | Лучший путь — official bulk dump + reproducible ingestion, а не undocumented web API. |
| ФССП search/status/result | [`search/physical`](https://api-ip.fssp.gov.ru/api/v1/search/physical), [`status`](https://api-ip.fssp.gov.ru/api/v1/status), [`result`](https://api-ip.fssp.gov.ru/api/v1/result) | ABSENT | Нужен typed async adapter, API key entitlement, URL secret redaction, deadline/backoff/cancel. |
| ЕФРСБ / КАД / СудАкт | URL в D3–D5 не указаны | ABSENT | Не принимать composite MCP за official source contract. |
| ITSOFT EGRUL mirror | `egrul.itsoft.ru` | ABSENT | Зеркало требует hash reconciliation с official publication. |
| Yandex / Yandex Maps | URL не указан | ABSENT | Только official/partner API; inferred account correlation — hypothesis. |
| VK, OK, Avito, Mail.ru, Rambler, Госуслуги | URL не указаны | ABSENT | В D2 это примеры identity signals, а не готовые источники. |

### 8.5. Афганистан и международные источники

| Источник | URL | Статус в проекте | Замечание |
| --- | --- | --- | --- |
| Da Afghanistan Bank reports | [dab.gov.af](https://www.dab.gov.af/index.php/Financial-Sector-Reports) | CATALOG: `af_dab_financial_reports` | Exact datasets/endpoints ещё не закреплены. |
| FinTRACA | [fintraca.gov.af](https://www.fintraca.gov.af/) | CATALOG: `af_fintraca_publications` | Publication inventory, не automated endpoint. |
| Mining transparency | [momp.gov.af](https://momp.gov.af/mining-transparency-portal) | CATALOG: `af_mining_transparency` | Нужны exact documents/feed и reuse terms. |
| Local media / Bakhtar | [bakhtarnews.af](https://bakhtarnews.af/) | QUARANTINE: `af_public_media_inventory` | Нужны source verification, language/media policy и fixtures. |
| Sentinel Hub / Sentinel-2 | URL в D1/D5 не указан | ABSENT | Нужены AOI registry, imagery license, cost/quota, raw raster provenance. |
| Google Earth Engine | URL в D5 не указан | ABSENT | Отделять imagery observation от analyst inference. |
| Pajhwok Afghan News API | URL не указан | ABSENT | Существование и условия API не подтверждены. |
| OCCRP Aleph | URL в D5 не указан | ABSENT | Dataset-by-dataset provenance/entitlement; не все records имеют один правовой режим. |
| OpenCorporates | URL в D5 не указан | ABSENT | Коммерческий API/license/attribution adapter. |
| ZoomInfo | URL в D5 не указан | ABSENT | В доке это только западный коммерческий ориентир; интеграция не предлагалась. |

## 9. Что уже применено, но не было системно описано в D1–D5

Пять исходных файлов сильно сфокусированы на регистрах и Telegram. В реальном репозитории уже
есть значительно больший cyber-recon контур. Я учитываю его в gap analysis, иначе итог был бы
неполным.

Текущее покрытие regional source catalog:

| Страна | Всего | Состояния | Active source IDs |
| --- | ---: | --- | --- |
| AF | 4 | 3 source-only, 1 quarantined | — |
| AM | 4 | 3 source-only, 1 manual | — |
| AZ | 4 | 3 source-only, 1 manual | — |
| BY | 4 | 2 source-only, 2 manual | — |
| GE | 4 | 3 source-only, 1 manual | — |
| IR | 4 | 2 source-only, 2 manual | — |
| KG | 5 | 1 active, 2 source-only, 1 manual, 1 quarantined | `kg_open_data_catalog` |
| KZ | 5 | 1 active, 3 source-only, 1 manual | `kz_legal_entities_open_data` |
| MD | 4 | 3 source-only, 1 manual | — |
| TJ | 3 | 2 source-only, 1 quarantined | — |
| UA | 6 | 3 active, 2 source-only, 1 manual | `ua_nazk_declarations`, `ua_data_gov_dataset_metadata`, `ua_prozorro_tender_feed` |
| UZ | 4 | 3 source-only, 1 manual | — |

| Upstream | URL | Локальный статус | Граница |
| --- | --- | --- | --- |
| OWASP Amass | [owasp-amass/amass](https://github.com/owasp-amass/amass) | RUN: `amass_enum` | DNS частично direct; exact domain authorization. |
| BBOT | [blacklanternsecurity/bbot](https://github.com/blacklanternsecurity/bbot) | RUN: `bbot_scan` | Только module/preset allowlist; mixed egress не скрывать. |
| FavFreak | [devanshbatham/FavFreak](https://github.com/devanshbatham/FavFreak) | RUN: `favfreak_favicon_scan` | Favicon correlation — сигнал, не identity proof. |
| gowitness | [sensepost/gowitness](https://github.com/sensepost/gowitness) | RUN: `gowitness_capture` | Bounded screenshot/browser artifact. |
| Holehe | [megadose/holehe](https://github.com/megadose/holehe) | RUN: `holehe_email_lookup` | Privacy-sensitive, default deny. |
| Ignorant | [megadose/ignorant](https://github.com/megadose/ignorant) | RUN: `ignorant_phone_lookup` | Privacy-sensitive, default deny. |
| IVRE | [cea-sec/ivre](https://github.com/cea-sec/ivre) | RUN: `ivre_query`, read-only | BYO read model; не `scan2db/db2view` в primary pipeline и не normalization layer. |
| Maigret | [soxoj/maigret](https://github.com/soxoj/maigret) | RUN: `maigret_lookup` | Username coincidence не merge. |
| Masscan | [robertdavidgraham/masscan](https://github.com/robertdavidgraham/masscan) | RUN: `masscan_scan` | Только authorized CIDR, raw Linux node, exclude list, low default rate. |
| OWASP Nettacker | [OWASP/Nettacker](https://github.com/OWASP/Nettacker) | RUN: `nettacker_scan` | Active allowlist; direct egress. |
| Nuclei | [projectdiscovery/nuclei](https://github.com/projectdiscovery/nuclei) | RUN: `nuclei_scan` | Только reviewed templates; task не передаёт arbitrary template/flags. |
| Photon | [s0md3v/Photon](https://github.com/s0md3v/Photon) | RUN: `photon_crawl` | Bounded crawl/depth/target. |
| Sherlock | [sherlock-project/sherlock](https://github.com/sherlock-project/sherlock) | RUN: `sherlock_lookup` | Restricted OSINT result. |
| SpiderFoot | [smicallef/spiderfoot](https://github.com/smicallef/spiderfoot) | RUN: `spiderfoot_scan` | Module allowlist и active target policy. |
| Toutatis | [megadose/toutatis](https://github.com/megadose/toutatis) | RUN: `toutatis_instagram_lookup` | Session только из mounted secret file. |
| TruffleHog | [trufflesecurity/trufflehog](https://github.com/trufflesecurity/trufflehog) | RUN: `trufflehog_repository_scan` | Verification egress disabled; secret findings должны quarantine/redact. |
| ZGrab2 | [zmap/zgrab2](https://github.com/zmap/zgrab2) | RUN: `zgrab2_grab` | Direct TCP по already authorized service observation. |
| ZMap | [zmap/zmap](https://github.com/zmap/zmap) | RUN: `zmap_scan` | Authorized CIDR, raw Linux node, blocklist. |
| Axiom | [pry0cc/axiom](https://github.com/pry0cc/axiom) | VENDORED + QUARANTINE | Нет Dockerfile/adapter/registry; распределённый arbitrary execution слишком широк. |
| GitDorker | [obheda12/GitDorker](https://github.com/obheda12/GitDorker) | VENDORED + QUARANTINE | Нет adapter; arbitrary queries/token handling не прошли gate. |
| reconFTW | [six2dez/reconftw](https://github.com/six2dez/reconftw) | VENDORED + QUARANTINE | Слишком широкий shell-orchestrator; не зарегистрирован. |
| Camoufox | [camoufox.com](https://camoufox.com/) | RUN: `company_profile` browser path | Proxy передаётся штатно; sensitive outbound headers удаляются. |

Здесь **RUN** означает наличие кода, образа/profile и тестов. Он не означает, что в этом аудите
я подтвердил запущенный production pod и живой ответ upstream-сервиса.

## 10. Статус слоя извлечения сущностей

| Возможность из D1–D5 | Фактический статус |
| --- | --- |
| Source-native hand-off | Есть `RawObservationV1`, deterministic identity, provenance, artifacts, tenant/project, sensitivity и retention validation. |
| Mapping gate | Реализован fail-closed projector, но конфиг имеет `mappings: []`; пять текущих source ID карантинены. |
| Cleaning/normalization | Есть schema-driven cleaner, whitespace, phone, INN, email, URL, ISO date. KZ/UA/BY/TJ-specific validators ещё не покрыты. |
| Extraction | Есть direct/regex/NER/computed, compiled patterns, confidence по полям. `striprtf`, production OCR и language-specific NLP отсутствуют. |
| Entity resolution | Есть exact/fuzzy, Fellegi–Sunter, ensemble, blocking, ML, active learning, review и reversible unresolve. |
| CIS transliteration | Специальных GOST/ICAO/passport alias generators и FuzzyRussian нет. |
| Graph/facts | Есть append-only fact substrate, typed links, Neo4j/PostgreSQL ports, temporal facts, claims/evidence и GraphRAG safety. |
| GEOINT | Есть `Observation`, GeoExtractor и PostGIS DDL; imagery acquisition/change analysis нет. |
| Multimodal evidence | Есть evidence fragments/anchors и OCR placeholders; тяжёлые backend-ы не подключены. |
| Privacy/governance | Есть RBAC/ABAC, field masking, sensitive-read audit, retention/legal hold/license/export policy, k-anonymity/l-diversity/t-closeness/DP baseline. |
| Evidence integrity | Есть content-addressed repository, metadata snapshots, Merkle transparency log, inclusion proofs и provenance statements. |

Вывод: технически entity-движок намного зрелее, чем его текущая подача данными. Главный
блокер — не отсутствие ещё одного matcher-а, а отсутствие утверждённых source mappings, schemas и golden
fixtures для уже активных потоков.

## 11. Что в D1–D5 нельзя принимать как технический факт

1. **«Открытый» не означает «разрешён массовый reuse».** Отдельно проверяются доступ, лицензия,
   персональные данны, retention и downstream export.
2. **Google-wrapper не является ссылкой на upstream.** В этом аудите исправлены `mcp-fns-check`, `mcp-sudact`,
   `OSINT-Tools-Belarus`, `osint-mcp-server` и `declarations.com.ua`.
3. **Demo endpoint не равен API contract.** Под вопросом `stats.gov.kz/api/juridical/...`,
   `opendatabot.ua/api/v3/company/...`, `e-register.am/api/v1/company/...`, KGD `/snr` и часть FSSP-примеров.
4. **«Без лимитов» — не архитектурное свойство.** Даже локальный дамп имеет license, freshness, storage,
   purpose и compute budgets.
5. **Веса entity matching из текста не являются моделью.** `phone=0.95`, `email=0.8`, `ID=1.0` и тому
   подобное требуют jurisdiction-specific labeled data, temporal validity, collision analysis и review.
6. **RTF regex не даёт юридическое заключение.** В примере `errors="ignore"` может терять символы, а 429/error
   смешиваются с пустым результатом.
7. **Пароль P12 и Base64 key нельзя класть в task.** Base64 — кодирование, а не защита. NCANode нужен в signer enclave.
8. **`curl -k` для загрузки root CA — supply-chain ошибка.** CA нужно доставлять как pinned artifact с SHA-256/подписью.
9. **`ur` — это Urdu, а не доказанная Pashto-модель.** OCR для Dari/Pashto нужно выбирать по benchmark-корпусу.
10. **SWIR anomaly `>0.15` — необоснованная эвристика.** Сезонность, облачность, sensor/processing level и AOI baseline
    должны входить в модель.
11. **Авторотация Telegram-аккаунтов для обхода бана не входит в production design.** `FLOOD_WAIT` ожидается;
    пул допустим для HA/разделения законных workload-ов, а не для обхода enforcement.
12. **403/CAPTCHA не являются сигналом для случайной смены proxy.** Они ведут в parking и новое operator decision.
13. **Роутинг по `.kz/.by/.ua` недостаточен.** Нужны exact source policy, DNS/IP validation, redirect allowlist,
    jurisdiction/contract и credential classification.
14. **В FSSP-примере есть явная ошибка:** `amount = item.get("bailiff")`. Псевдокод не может быть fixture/schema.

## 12. Прагматичный план внедрения

### P0. Закрыть уже оплаченный технический долг

1. Добавить golden fixtures для `kz_legal_entities_open_data`, `ua_nazk_declarations`,
   `ua_data_gov_dataset_metadata`, `ua_prozorro_tender_feed`, `kg_open_data_catalog`.
2. Утвердить source-to-entity mappings и типы Dataset, SourceDocument, Tender, Organization, Contract,
   PublicOfficial; не тащить normalization назад в worker.
3. Прогнать replay на зафиксированных raw observations, измерить quarantine/error/lineage coverage.
4. После этого называть пять потоков сквозными.

### P1. Официальные и высокоценные feeds

1. E-Data/Spending: проверить API contract и добавить typed pagination/outcome adapter.
2. ЕДРСР official dumps: isolated RTF ingest, content hash, encoding detection, parser warnings; semantic extraction downstream.
3. КЗ госзакупки OWS v3: dedicated adapter с SecretRef и contract quota.
4. ФНС bulk ЕГРЮЛ: сравнить `ru-egrul` и `egrul_fts_api`, выбрать один reproducible batch/read path.
5. ФССП: писать по official spec, а не включать beta client в primary path.

### P2. Telegram как отдельная collection domain

1. Сначала реализовать узкий Telethon connector для allowlisted public channels.
2. Сохранять message/media/reply/forward как raw observations с channel ID, message ID, edit/delete state,
   timestamps, content hash и session/account reference.
3. Ввести FLOOD_WAIT-aware coordinator, закреплённую account/session, no rotation-on-ban, media budgets.
4. Для private chats требовать entitlement + membership evidence + case approval + tighter retention.
5. Только потом benchmark Groupint против tg-archiver. Groupint логичнее как analyst graph service,
   tg-archiver — как архиватор.

### P3. Региональный enrichment downstream

1. Добавить versioned правила транслитерации с указанием стандарта, не мутируя raw value.
2. Провести benchmark Russian-Transliterator/FuzzyRussian против текущих resolver features.
3. Добавить official-test-vector validators для ИИН/БИН, УНП, ЕДРПОУ/РНОКПП по мере наличия
   надёжной specification.
4. Калибровать resolution по jurisdiction-specific labeled pairs и хранить explanation/review.

### P4. Тяжёлые и специальные workloads

1. OCR service с benchmark на Dari/Pashto/Persian и юридических сканах.
2. GEOINT acquisition с AOI registry, imagery license, cloud mask, baseline/model version и analyst validation.
3. NCANode signer enclave только после появления реального SmartBridge/eLicense contract.
4. Per-source CA bundles с pinned artifacts; не менять global trust store.

### P5. Сторонние MCP и аналитические комбайны

MCP имеет смысл включать после того, как direct official/bulk paths дадут baseline по качеству, freshness и стоимости.
Каждый MCP запускается как недоверенный adapter: pinned digest, SBOM, non-root/read-only, method allowlist,
egress allowlist, mTLS, timeout, bounded output, schema validation и immutable audit. Прямой доступ AI-агента к произвольному
MCP method не нужен.

## 13. Критерий готовности нового intelligence-источника

Legacy `active` в старом acquisition catalog означает только
`acquisition_status=active`. End-to-end источник получает целевые состояния
`SourceProfile=production` и `projection_status=QUERYABLE` только если
одновременно есть:

- canonical owner и точный HTTPS endpoint/feed/version;
- договор, лицензия или official open-data terms, purpose и allowed operations;
- classification, jurisdiction, retention, deletion/export policy и legal hold behavior;
- authentication через SecretRef/SessionRef, но не task payload;
- exact request schema, pagination/cursor, rate/quota, retry budget, deadline и cancellation;
- redirect/DNS/egress policy, strict TLS и per-source trust bundle при необходимости;
- bounded response/artifact, hash, source timestamp, parser/tool revision и raw preservation;
- challenge behavior `detect → evidence → park → approve/deny → resume`, без скрытой смены личности/маршрута;
- golden success/empty/error/rate-limit/challenge/schema-drift fixtures;
- `RawObservation` contract test и запрет semantic normalization в acquisition;
- downstream mapping/schema/privacy review и replay до снятия quarantine;
- owner, runbook, alerts, SLO, cost budget и kill/circuit-breaker path.

## 14. Сырые и исправленные URL из исходных файлов

Этот раздел нужен, чтобы ни одна техническая ссылка не потерялась, но плохой URL не выглядел как
утверждённая интеграция.

| Тип | URL | Решение |
| --- | --- | --- |
| Local signer example | `http://localhost:14579/api/xml/sign` | Только loopback/Unix socket в signer enclave; не публиковать порт. |
| Russian root CA | [russian_trusted_root_ca_2022.crt](https://gu-st.ru/content/Other/doc/russian_trusted_root_ca_2022.crt) | Получать через trusted artifact pipeline с pin, не `curl -k`. |
| Russian subordinate CA | [russian_trusted_sub_ca_2022.crt](https://gu-st.ru/content/Other/doc/russian_trusted_sub_ca_2022.crt) | Те же требования. |
| RuCaptcha submit | `http://rucaptcha.com/in.php` | Небезопасный HTTP URL из D5; не использовать. |
| RuCaptcha poll | `http://rucaptcha.com/res.php?...` | Токен в query string и HTTP; не переносить в production. |
| Google-wrapped repo | `https://www.google.com/search?q=https://github.com/atomno-mcp/mcp-fns-check` | Заменено на direct GitHub URL в разделе 6. |
| Google-wrapped repo | `https://www.google.com/search?q=https://github.com/atomno-mcp/mcp-sudact` | Заменено на direct GitHub URL. |
| Google-wrapped repo | `https://www.google.com/search?q=https://github.com/int-sector/OSINT-Tools-Belarus` | Заменено на direct GitHub URL. |
| Google-wrapped repo | `https://www.google.com/search?q=https://github.com/osintukraine/osint-mcp-server` | Заменено на direct GitHub URL. |
| Google-wrapped portal | `https://www.google.com/search?q=https://declarations.com.ua/` | Заменено на direct portal URL; не считается официальным НАЗК API. |
| Illustrative API | `https://stats.gov.kz/api/juridical/by/bin/?bin={bin}&lang=ru` | Не активирован; требует official spec. |
| Illustrative API | `https://opendatabot.ua/api/v3/company/{target_id}` | Не активирован; требует договор и current docs. |
| Illustrative API | `https://www.e-register.am/api/v1/company/{target_id}` | Не активирован; требует official spec. |
| Legacy/raw URL | `http://egr.gov.by/` | В D5 был HTTP; в каталоге используется `https://egr.gov.by/`. |
| Legacy/raw URL | `http://www.andoz.tj/` | В D5 был HTTP homepage; текущий profile ссылается на HTTPS registry page. |
| Legacy/raw URL | `https://github.com/LonamiWebs/Telethon` | Ссылка из D2; canonical development переехал на Codeberg. |
| Raw portal root | `https://data.egov.kz/` | В профиле закреплены более точные dataset/API URL. |
| Raw portal root | `https://www.cadastre.am/` | В профиле закреплена страница provision of information. |
| Raw signer base | `http://localhost:14579` | Точное значение из D1; не production network contract. |
| Raw CAPTCHA poll | `http://rucaptcha.com/res.php?key={ru_captcha_key}&action=get&id={task_id}&json=1` | Не использовать: HTTP и secret в query string. |
| Duplicate example variant | `https://stats.gov.kz/api/juridical/by/bin/?bin={bin_code}&lang=ru` | Вариант из D3 — неподтверждённый шаблон. |
| Duplicate example variant | `https://stats.gov.kz/api/juridical/by/bin/?bin={target_id}&lang=ru` | Вариант из D5 — тот же неподтверждённый шаблон. |

## 15. Итоговое решение

1. Я не заменяю текущий scheduler на Prefect/Airflow: реальной нехватки orchestration не видно.
2. Я оставляю IVRE query-only. Его ingestion/normalization не нужны между acquisition и entity extraction.
3. Я не внедряю ClickHouse только потому, что в доках написано «миллиарды строк». Сначала benchmark законных
   bulk datasets против PostgreSQL/object-store/search projection.
4. Я выбираю direct official/bulk adapters перед MCP-комбайнами. Они проще для provenance, audit, schema и cost control.
5. Я выношу Telegram в отдельный domain со своими account/session/rate/privacy политиками, а не делаю его флагом
   generic regional worker.
6. Я помещаю OCR, transliteration, fuzzy matching, FtM и semantic extraction в entity/evidence layer.
7. Я не считаю доксинг-боты и неизвестные базары баз штатным intelligence source. Договорный/forensic archive
   может обрабатываться, но только в governed enclave с chain of custody и case-bound access.

Ближайшая рациональная цель — не скачать ещё двадцать GitHub-проектов, а довести до доказуемого
сквозного результа пять уже активных official-source потоков. После этого P1/P2 дадут реальное
расширение intelligence coverage, а не театр интеграций.

## 16. Как использовать референс CVEG/AI-CVEG

Описание R1 полезно как продуктовая capability-модель, но не как проверенная
техническая спецификация. Текст частично повторяется, первичные ссылки
`[1]`–`[21]` не раскрыты, а заявления о скорости, масштабе, прогнозах и
атрибуции не сопровождаются воспроизводимыми метриками. Поэтому ниже я
перевожу маркетинговые формулировки в проверяемые и допустимые свойства
продукта.

Подробные архитектурные контракты уже зафиксированы в:

- [целевой enterprise-архитектуре](ENTERPRISE_INTELLIGENCE_PLATFORM_ARCHITECTURE_RU.md);
- [технической спецификации автономного control plane](AUTONOMOUS_CONTROL_PLANE_TECHNICAL_SPEC_RU.md);
- [security control plane](SECURITY_CONTROL_PLANE_RU.md);
- [общем обзоре системы](SYSTEM_OVERVIEW_RU.md).

Этот раздел не дублирует их. Он отвечает на прикладной вопрос: **что ещё нужно
сделать, чтобы система стала цельным продуктом, а штатная работа выполнялась
через интерфейс**.

Порядок ниже — порядок зависимостей и exit gates, а не календарное обещание.
Числовые SLO являются начальными целями до фиксации workload/capacity profile
и становятся обязательством только после определения SLI и нагрузочного
benchmark.

### 16.1. Отдельные оси зрелости

Одного статуса `RUN` недостаточно: наличие adapter-а и теста не доказывает
наличие данных, deployment-а или интерфейса. Для продуктового планирования
каждый модуль нужно оценивать по независимым осям.

| Ось | Значения |
| --- | --- |
| Код | `ABSENT` → `PARTIAL` → `RUN` |
| Данные | `NONE` → `RAW` → `MAPPED` → `QUERYABLE` |
| Эксплуатация | `NOT_DEPLOYED` → `CANARY` → `PROD` |
| Operator UX | `NONE` → `API` → `OPERATOR_UI` |
| Analyst UX | `NONE` → `API` → `ANALYST_UI` |
| Admission decision | `DENY/QUARANTINE` → `SOURCE_REVIEWED` → `PURPOSE_CASE_AUTHORIZED` |
| Entitlement | `NONE` → `PENDING` → `ACTIVE`; терминальные состояния: `EXPIRED/REVOKED` |

`Legal basis` и `access class` хранятся отдельными атрибутами, например
`open_terms`, `contract`, `RoE` или `case_order`: договор не является
«более зрелой» формой допуска и сам по себе не разрешает любую операцию.
Operator UI и Analyst UI также независимы. Поэтому зрелость не сворачивается
в один скалярный `minimum`: каждый release gate задаёт обязательный профиль
по всем осям.

### 16.2. Проверенный live-snapshot на 2026-07-17

Последний deployment gate подтвердил только защищённый control baseline:

| Контур | Проверенное состояние |
| --- | --- |
| Redis | `healthy`; создан только пустой служебный stream/group, пользовательских задач и результатов нет. |
| Control API | `healthy`, non-root, read-only rootfs, доступен только через loopback `127.0.0.1:8090`. |
| Proxy/egress | Authenticated management/forward probes прошли; direct public egress из control container блокируется; exact firewall checker зелёный. |
| Acquisition workers и scheduler | Не запущены, поскольку downstream Entity остаётся NO-GO. |
| Entity/API/worker/outbox | Не развернуты: default API использует in-memory storage, DSN не собран в production factory, mappings пусты. |
| Web UI / Oracle / graph explorer | Отсутствуют. |
| Проверка кода текущей ветки rollout | `317 passed, 24 skipped`; это contract baseline, а не доказательство полного продукта. |

Корректное название текущего состояния:
`DEPLOYED_CONTROL_ONLY`, а не «production intelligence platform».

Audit locator этого оперативного snapshot-а: release
`/home/q/intelligence-platform/releases/20260717-v5/orchestrator`, image tag
`local/scraper-orchestration:20260717-v5-41dba8ce`, manifest-list digest
`sha256:eb37e78188e9ded114bda87dbc7d15375067c5a995baa0bbab71d92002a8ee36`,
loopback endpoint `127.0.0.1:8090`, журнал сессии
`~/Desktop/CHAT_CONTEXT_EXPORT_FULL_2026-07-17_RU.md`,
`verified_at=2026-07-17`.
Точный UTC timestamp, image/config digests, полный command receipt и причины
`24 skipped` в этот документ не перенесены, поэтому snapshot является
операционным ориентиром, а не compliance evidence. До promotion они должны
попасть в подписанный deployment receipt.

## 17. Gap-анализ относительно возможностей CVEG

| Возможность референса | Что уже есть | Чего не хватает до продукта | Итог |
| --- | --- | --- | --- |
| Обнаружение цифровой инфраструктуры | Code-level `RUN`, live `NOT_DEPLOYED`: Masscan, ZMap, ZGrab2, Amass, BBOT, Nuclei, Nettacker, IVRE query; target admission, rate и artifact limits | Реестр ProgramAuthorization/RoE и exclusions, campaign planner, безопасный continuous inventory, fingerprint catalog, change history, dedupe, поиск и UI запуска/мониторинга | **PARTIAL:** инструменты есть, продукта attack-surface management нет |
| Device/service fingerprinting | Code-level adapters есть, live `NOT_DEPLOYED`; scanner observations пока не образуют queryable inventory | Версионированная модель Asset/Service/Certificate/Technology, temporal state, confidence, reconciliation и analyst review | **DATA=NONE / NOT_DEPLOYED** |
| Корреляционный граф | Code/contracts есть, live `NOT_DEPLOYED`: facts/claims/evidence, entity resolution, reversible merge, Neo4j/PostgreSQL ports, temporal links | Активные mappings, durable fact runtime, outbox/materializer, graph gateway, policy-filtered read model, visual explorer и merge-review UI | **PARTIAL / DATA-BLOCKED** |
| «Оракул» | GraphRAG safety и citation primitives | LLM/model gateway, permission-aware retrieval, chat/session API, citations UI, abstention/evals, prompt-injection/DLP и cost/model audit | **FOUNDATION ONLY** |
| Предиктивный риск | Temporal facts и confidence models как сырьё | Asset/version history, vulnerability/advisory enrichment, explainable risk/attack-path model, calibration/backtesting, drift и what-if UI | **ABSENT AS PRODUCT** |
| Цифровой суверенитет | Jurisdiction/source metadata, Geo/PostGIS contracts и provenance | RDAP/ASN/BGP/DNS/TLS/hosting evidence, route/vendor dependency graph, versioned methodology, uncertainty/freshness, map/drill-down UI | **FOUNDATION ONLY** |
| Identity correlation | Code/contracts есть, live `NOT_DEPLOYED`: entity resolution, restricted OSINT adapters, masking и audit contracts | Только case-bound DFIR workflow с legal basis, dual approval, high-precision threshold, human review и reversible decisions | **CASE_ONLY / DEFAULT DENY** |
| IoT/OT/медицинские системы | Общие recon tools есть на code/catalog уровне, live `NOT_DEPLOYED` | Passive-first profiles, safe fingerprints, maintenance windows, protocol-specific budgets, state-change prohibition, kill switch и отдельное approval | **ABSENT AS SAFE WORKFLOW** |
| Закрытый пользовательский продукт | Token-scoped control endpoints и library-level RBAC/ABAC | OIDC/MFA, tenant/project/case context, session management, trusted ActorContext, BFF, полноценный UI и administration plane | **API FOUNDATION ONLY** |
| Отчёты и инциденты | Evidence/artifact/audit primitives | Case workspace, report builder, signed snapshot, governed export, watchlists, alerts, incident lifecycle и runbooks UI | **PARTIAL / NO UI** |

Ключевой вывод: главный дефицит — уже не ещё один scanner или matcher, а
**durable product/control plane**, сквозные данные и интерфейс аналитика.

## 18. Что означает «полноценная система»

Система считается полноценной, когда оператор и аналитик без прямого доступа к
Redis, PostgreSQL, Neo4j, object storage или shell проходят через интерфейс
полный сценарий:

```text
tenant/project/case
  -> authorization / RoE / purpose
  -> source or collection campaign
  -> policy preview and approval
  -> governed execution
  -> RawObservation + immutable evidence
  -> mapping / normalization / entity resolution
  -> facts / graph / findings
  -> analyst review
  -> report / governed export / alert
```

CLI остаётся только для bootstrap и break-glass recovery. Такое действие
должно иметь отдельную авторизацию, incident/case reference и audit record.

### 18.1. Целевая продуктовая граница

```text
Browser
  -> same-origin Web UI / BFF
  -> Identity + Policy Gateway
     -> Case / Scope / RoE services
     -> Collection Control API -> Redis Streams -> governed workers
     -> Entity / Search / Graph gateways
     -> Evidence gateway
     -> Approval / Export / Incident / Audit services
     -> Oracle retrieval gateway

PostgreSQL      = tenants, projects, cases, workflow, facts, source of truth
Object storage  = immutable raw artifacts and evidence
Neo4j           = rebuildable graph projection, not source of truth
Search index    = rebuildable serving projection after benchmark
Redis           = execution/coordination bus, not durable product database
```

Browser никогда не получает service credentials и не обращается напрямую к
data plane. Любая mutation проходит versioned command API, policy decision,
idempotency key, optimistic concurrency и immutable audit.

### 18.2. Основные продуктовые ресурсы

| Контур | Ресурсы |
| --- | --- |
| Identity и контекст | `Tenant`, `User`, `Group`, `RoleBinding`, `ActorContext`, `Session` |
| Допуск | `Project`, `Case`, `ProgramAuthorization`, `Scope`, `RoE`, `SourceEntitlement`, `PolicyDecision` |
| Источники и качество данных | `SourceProfile`, `SchemaRevision`, `MappingRevision`, `Fixture`, `Replay`, `DataQualityIssue` |
| Исполнение | `Campaign`, `Run`, `Task`, `Challenge`, `ApprovalRequest`, `ApprovalLease`, `Budget` |
| Данные | `RawObservation`, `Artifact`, `Entity`, `Fact`, `Relationship`, `Finding`, `Exposure` |
| Inventory, риск и суверенитет | `Fingerprint`, `Advisory`, `Vulnerability`, `RiskAssessment`, `AttackPathHypothesis`, `SovereigntyAssessment` |
| Аналитика | `SavedQuery`, `GraphView`, `Watchlist`, `Alert`, `Hypothesis`, `AnalystNote` |
| Выход | `Report`, `ExportGrant`, `SignedSnapshot`, `Notification` |
| Governance | `AuditEvent`, `RetentionPolicy`, `LegalHold`, `ModelRun`, `Incident`, `KillSwitch` |
| AI | `ModelVersion`, `OracleThread`, `RetrievalReceipt`, `AnswerClaim`, `ExecutionPlanProposal` |

### 18.3. Обязательные state machines

| Объект | Состояния и допустимые ветви |
| --- | --- |
| SourceProfile | `draft → fixture_verified → policy_reviewed → canary → production`; `canary/production → paused → retired` |
| MappingRevision | `draft → golden_replay → review`; `review → approved → active → superseded`; `review → rejected` |
| ProgramAuthorization/RoE | `draft → legal_review`; `legal_review → approved → active → suspended/revoked/expired`; `legal_review → rejected` |
| Campaign | `draft → validated`; `validated → scheduled` либо `validated → awaiting_approval → approved → scheduled`; `awaiting_approval → rejected/cancelled`; `scheduled → active → paused/completed/cancelled` |
| Run | `queued → claimed → running`; `running → parked → running`; `running → completed/partial/failed/cancelled` |
| Challenge | `detected → parked → approval_requested`; `approved → resumed → closed`; `denied/expired → closed` |
| ApprovalRequest | `requested → pending`; `pending → approved/denied/expired/cancelled` |
| ApprovalLease | `issued → active → consumed/revoked/expired` |
| ExecutionPlanProposal | `draft → validated → policy_review`; `policy_review → accepted/rejected`; `accepted → compiled_to_new_plan → superseded` |
| Entity review | `candidate → review`; `review → approved → merged → superseded/unmerged`; `review → rejected` |
| Watchlist | `draft → active`; `active ↔ muted`; `active/muted → retired` |
| Alert | `new → acknowledged → investigating → resolved/false_positive` |
| Finding | `new → triaged`; `triaged → accepted → mitigated → closed`; `triaged → false_positive → closed` |
| Report | `draft → review`; `review → approved → published → superseded/revoked`; `review → rejected` |
| ExportGrant | `draft → policy_preview → awaiting_approval`; `approved → building → ready → expired/revoked`; `denied → closed`; `building → failed` |
| Incident | `detected → triaged → contained → recovered → postmortem → closed` |

Legacy migration mapping фиксируется явно:
`acquisition_status=active` не повышает SourceProfile выше `canary` и оставляет
`projection_status=NOT_READY/QUARANTINED`, пока mapping/golden replay не
пройдены. Только целевой gate даёт `SourceProfile=production` и
`projection_status=QUERYABLE`.

State transition выполняется только domain command-ом с actor, reason,
expected version и audit receipt. `compiled_to_new_plan` не наследует
authority Oracle proposal: новый plan начинает свежий
policy/approval/lease lifecycle.

## 19. Роли и разделение полномочий

| Роль | Основные права |
| --- | --- |
| `platform_admin` | IdP, infrastructure integrations и system settings; роль не даёт автоматического доступа к PII/кейсам. |
| `tenant_admin` | Пользователи, группы, проекты, лимиты и политики своего tenant. |
| `program_owner` | Scope, RoE, contracts, exclusions, budget и срок программы. |
| `operator` | Sources, campaigns, jobs, schedules, workers, challenges и DLQ. |
| `analyst` | Search, assets/entities, graph, cases, hypotheses, Oracle и drafts отчётов. |
| `reviewer` | Entity resolution, mappings, schema drift, evidence/data-quality review. |
| `approver` | Sensitive collection, source activation, export, PII unmask и high-risk merge. |
| `compliance_auditor` | Policy decisions, retention/legal hold и immutable audit. |
| `incident_responder` | Pause/circuit breaker, kill switch, containment и recovery workflow. |
| `readonly` / `executive` | Агрегированные dashboards и утверждённые reports без raw evidence/PII. |

Для критических действий обязательны separation of duties и two-person
approval. Пользователь не утверждает собственный sensitive action, а
`platform_admin` не получает доступ к содержимому только потому, что
обслуживает кластер. Полномочие approver выдаётся не глобально, а по
capability и контексту: tenant/project/case, source class, sensitivity,
budget и jurisdiction.

Исключение — аварийное усиление ограничений: authorized incident responder
может немедленно активировать deny/pause/kill с reason и audit. Снятие или
ослабление блокировки требует step-up и независимого/two-person approval.

## 20. Карта единого интерфейса

Верхняя панель всегда показывает:
`tenant → project/program → case`, environment, purpose, security label,
notifications и pending approvals. Смена контекста должна менять policy scope
всех запросов, а не только визуальный фильтр.

| Экран | Что он должен позволять |
| --- | --- |
| **Overview / Command Center** | Health, freshness, active runs, queue lag, source degradation, approval SLA, findings/risk changes, incidents и budgets. |
| **Projects / Cases** | Создать case, purpose, срок, юрисдикцию, участников, legal basis, notes, hypotheses и linked runs. |
| **Scope & RoE** | Домены/CIDR/ASN, ports/methods, exclusions, rate, time window, proof of authority, opt-out и immutable revision. |
| **Sources / Integrations** | Owner/license/access class, entitlement, quota, health, schema revision, fixtures, mappings, replay и version diff; только metadata SecretRef. |
| **Campaigns / Jobs** | Wizard, immutable plan preview, cost/rate/risk, policy decision, schedule, dry-run, launch, pause/cancel/retry и lineage. |
| **Live Runs** | Timeline, sanitized events, task states, worker/stream lag, artifacts, deadline, budget и exact failure reason. |
| **Review Center** | Approvals, challenges, DLQ, mapping/schema drift, entity resolution и export decisions side-by-side с evidence/diff. |
| **Universal Search / Inventory** | Faceted search по host/service/domain/certificate/company/person/document/finding с временным срезом. |
| **Asset / Entity Card** | Current/history facts, confidence, contradictions, provenance, relationships, exposures, findings и evidence drawer. |
| **Graph Explorer** | Bounded expansion, type/depth filters, path search, time slider, snapshot diff, confidence labels и переход к evidence. |
| **Map / Sovereignty** | Hosting/ASN/jurisdiction/vendor dependencies с source, freshness, uncertainty и drill-down. |
| **Risk / Scenarios / Models** | Versioned methodology, what-if scenarios, attack paths, backtests, calibration, drift, model comparison и rollback. |
| **Watchlists / Alerts** | Изменения assets, новые связи, source/schema drift, risk thresholds и notification routing. |
| **Oracle** | Case-scoped chat, citations, confidence, caveats, retrieval scope и proposal будущего плана без прямого исполнения. |
| **Reports / Exports** | Templates, snapshot time, evidence coverage, redaction preview, approval, signed manifest, expiring delivery и export audit. |
| **Incidents** | Operational, source, policy, security и data-quality incidents; owner, timeline, runbook, containment и postmortem. |
| **Administration / Audit** | Users, groups, roles, policies, budgets, retention/legal hold, model/template registry, audit explorer и backup status. |

### 20.1. Обязательные UX-свойства

- один объект открывается по stable opaque ID из поиска, графа, case и отчёта;
- каждый fact, finding и edge раскрывается до source-native evidence;
- любая destructive/high-risk action показывает точный diff, scope, budget,
  expiry и approval requirement до подтверждения;
- live status приходит через resumable SSE с `Last-Event-ID`; polling остаётся
  fallback;
- длинные операции асинхронны и возвращают durable `job_id`;
- таблицы, граф и карта используют server-side pagination/aggregation;
- UI не принимает raw Cypher, SQL, shell, arbitrary URL, template или module;
- target — WCAG 2.2 AA: automated checks плюс ручная keyboard и
  screen-reader acceptance; release browser matrix — current и previous
  major Chrome/Edge/Firefox и current Safari;
- Unicode/locale/time-zone поддерживаются явно; UI показывает исходное и
  нормализованное значение без потери source-native формы;
- error state содержит reason code, correlation ID и безопасное действие,
  а не только «что-то пошло не так».

## 21. Ключевые пользовательские workflow

### 21.1. Запуск разрешённого сбора

```text
case/purpose
  -> source/tool template
  -> authorized scope + exclusions
  -> budget/rate/time window
  -> immutable plan preview
  -> policy decision
  -> approval when required
  -> execution and live status
  -> RawObservation/evidence
  -> mapping/entity/finding
  -> case timeline
```

Out-of-scope target должен блокироваться до queue и повторно в executor.
`Cancel`/kill switch проверяются не только в API, но и в worker/process tree.

### 21.2. Подключение источника

```text
draft SourceProfile
  -> canonical owner/license/access review
  -> SecretRef/SessionRef metadata
  -> fixtures and schema
  -> mapping + golden replay
  -> privacy/retention/export review
  -> approval
  -> canary
  -> production
```

Через UI управляются profile, entitlement, fixtures, mapping review, replay и
activation уже reviewed adapter-а. Загрузки или исполнения произвольного
adapter-кода из браузера нет: новый executable adapter проходит
version-controlled CI и security review.

### 21.3. Аналитическое расследование

```text
search/watchlist/alert
  -> asset or entity card
  -> temporal facts and graph
  -> evidence review
  -> hypothesis/note
  -> additional approved collection
  -> resolution review
  -> report/export
```

### 21.4. Challenge и ручное решение

```text
detect -> park -> bounded evidence -> approval request
  -> independent decision -> one-time lease -> resume exact step
```

`403`/CAPTCHA не должны скрыто менять proxy, аккаунт или identity.

### 21.5. Oracle

Ответ содержит claims, evidence IDs, confidence, временной срез и caveats.
Oracle может создать `ExecutionPlanProposal`, но не исполняет его: proposal
компилируется заново и проходит те же policy/approval, что ручной план.

### 21.6. Governed export

```text
dataset selection
  -> policy and license preview
  -> field masking/redaction
  -> evidence/citation coverage
  -> approval
  -> async immutable package
  -> signed manifest
  -> expiring/revocable access grant
```

Revoke прекращает будущий доступ по grant/URL, но не может отозвать уже
скачанные bytes. Выданная копия остаётся под watermark, signed manifest,
contract и incident/deletion workflow.

## 22. UI/BFF и API-контракт

### 22.1. Базовая технологическая граница

| Слой | Базовое решение |
| --- | --- |
| Web | TypeScript + React; вариант Next.js BFF против static SPA + отдельный BFF фиксируется после auth/operations spike. |
| API | Versioned REST/OpenAPI commands и snapshot queries; generated typed frontend client. |
| Live updates | SSE first; WebSocket только для действительно двустороннего интерактивного workflow. |
| Identity | OIDC Authorization Code + PKCE, MFA/step-up, Secure/HttpOnly/SameSite session; никаких API token в `localStorage`. |
| Workload identity | mTLS и short-lived audience-bound credentials между BFF/services/workers; deny при неизвестном workload/audience. |
| Policy | Trusted short-lived `ActorContext`; проверка в BFF и повторно в domain service/executor. |
| Search | PostgreSQL FTS/faceted baseline; отдельный search engine только после workload benchmark. |
| Graph | PostgreSQL facts как source of truth, Neo4j как rebuildable projection; Cytoscape.js/Sigma.js выбираются benchmark-ом. |
| Map | MapLibre-compatible client с серверными bounded tiles/aggregates и provenance metadata. |
| AI | Provider-agnostic model gateway, authorized retrieval, claim/citation validator, DLP и model/cost audit. |

Новые API domains: `session/context`, `projects/cases`, `authorizations/scopes`,
`sources/entitlements`, `campaigns/runs/tasks`, `artifacts/results`,
`entities/search/graph`, `inventory/assets/fingerprints`,
`risk/scenarios/models`, `sovereignty/assessments/map`, `reviews`,
`watchlists/alerts`, `oracle/threads/proposals`, `reports/exports`,
`incidents`, `policies/budgets` и `admin/audit`.

### 22.2. Обязательные API-свойства

- cursor pagination и stable sorting;
- idempotency key для mutation;
- ETag/version для optimistic concurrency;
- opaque external IDs;
- actor/purpose/case binding;
- structured reason codes;
- request/decision/receipt correlation;
- secret redaction в logs/traces/errors;
- field-level masking до serialization;
- policy-filtered caching;
- CSRF-защита cookie mutations через token и строгие
  Origin/Fetch-Metadata checks; exact OIDC redirect allowlist, CORS deny by
  default и session-fixation protection;
- CSP с `frame-ancestors`, context-aware escaping/sanitization, sandboxed
  hostile evidence preview/download, upload malware/content-type checks и
  rate/abuse limits;
- SSE policy-filtered при открытии и каждом reconnect/replay; revoke или
  смена tenant/case немедленно обрывает stream и запрещает старый cursor;
- async job receipt вместо долгого HTTP request;
- audit и outbox в той же DB transaction, где меняется durable state.

### 22.3. Управляемые capabilities

Текущего `challenge.resume` недостаточно. Нужны отдельные capabilities:

- `authorization.approve` и `authorization.revoke`;
- `scope_or_roe.publish` и `scope_or_roe.change`;
- `job.execute_active`;
- `source.activate`;
- `source.change_entitlement`;
- `export.sensitive`;
- `pii.unmask`;
- `resolution.high_risk_merge`;
- `policy.publish`;
- `model.promote`;
- `kill_switch.activate`;
- `kill_switch.reset_or_disable`;
- `break_glass.invoke`;
- `retention_or_legal_hold.change`.

Authority и lease связываются с capability, tenant/project/case,
legal basis, entitlement/source-policy revision, purpose, source class,
sensitivity, jurisdiction, exact digest, budget, actor, approver, TTL и
nonce; `contract_ref` опционален и не заменяет RoE. Повторное использование
запрещено.
`kill_switch.activate` — немедленное fail-safe действие одного authorized
incident responder; `reset_or_disable` требует step-up и независимого
two-person approval.

## 23. Roadmap до управления через интерфейс

Security, privacy, durability и kill controls внедряются shift-left на каждом
этапе. Этап финального hardening ниже подтверждает их совместную работу, а не
является моментом, когда безопасность впервые появляется.

### Этап 0. Доказуемый durable backend

Нужно:

- production settings/factory вместо in-memory Entity API;
- PostgreSQL migrations, совместимый runtime и tenant-scoped RLS для
  `Tenant`, `Project`, `Case`, `ProgramAuthorization`, `Campaign`, `Run`,
  `Task`, `ApprovalRequest/Lease`, `Report`, `Incident`,
  objects/facts/links/reviews/outbox/audit и их event history;
- fail-closed backend enforcement для policies, budgets, entitlements,
  retention/legal hold и export до любого job, search/read или export; этап 4
  добавляет administration UI, а не впервые включает эти controls;
- Redis projector, Entity worker и outbox publisher как отдельные executable
  processes с startup/reclaim/shutdown/health;
- S3-compatible evidence API с upload/verify/commit/ACK protocol: artifact
  принят только после durable object, verified hash и committed manifest;
  outbox атомарен с DB metadata, но не изображает общую ACID transaction с S3;
- crash-window tests для object-without-metadata, metadata-with-delayed-outbox,
  duplicate replay, orphan GC и checksum mismatch;
- Vault-compatible SecretRef/SessionRef, KMS-signed leases, immutable audit и
  первый доказанный backup/restore metadata/events/evidence; immutability
  действует в пределах retention/legal hold, после expiry выполняется
  authorized deletion/crypto-erasure с tombstone и audit receipt;
- source mappings и success/empty/error/schema-drift golden fixtures для всех
  пяти текущих `acquisition_status=active` feeds;
- минимальная policy-filtered PostgreSQL fact/evidence serving projection и
  query gateway, достаточные для stage-0 replay/readback;
- единые opaque IDs и event schema для UI.

**Exit gate:** restart/replay не теряет case/job/fact; все пять feeds проходят
`RawObservation → fact/evidence → serving projection` на перечисленных fixture
классах; backend governance блокирует job/read/export без действующих
entitlement/purpose/retention rules; cross-tenant negative и crash-window
tests зелёные; каждый displayed field трассируется до evidence; restore
metadata/events/evidence доказан.

### Этап 1. Identity и UI/BFF shell

Нужно:

- OIDC/MFA/session/logout/revoke и exact redirect allowlist;
- tenant/project/case switcher и trusted ActorContext;
- RBAC + ABAC, purpose binding, field masking;
- mTLS/workload identity и audience-bound service credentials;
- UI design system, routing, error/empty/loading states, WCAG 2.2 AA и
  зафиксированная browser matrix;
- CSP/frame protection, CSRF/session-fixation/CORS/XSS defenses, hostile
  evidence sandbox и upload/rate/abuse controls;
- canonical audit для login, sensitive reads и всех mutations.

**Exit gate:** browser не видит service credentials; revoke укладывается в
candidate SLI во всех services/caches/SSE, включая negative test на stale
session/cache; privilege/cross-tenant и web-security E2E tests зелёные;
closed ingress не используется вместо authentication.

### Этап 2. Operator Console MVP

Нужно:

- Overview, Sources, Campaigns/Jobs, Live Runs;
- мастер scope/RoE/budget/plan preview;
- run/replay только заранее reviewed и fixed active profiles; создание,
  изменение, canary activation и rollback источника остаются этапом 4;
- pause/cancel/retry, challenges, approvals, DLQ;
- health/freshness/quota/cost и policy-filtered resumable SSE;
- distributed pause/deny/kill с fail-closed egress watchdog.

**Exit gate:** requester создаёт и отслеживает job, а sensitive job подтверждает
независимый authorized approver; self-approval/role-confusion negative E2E
зелёные; cancel, emergency kill и stale-SSE revoke укладываются в hard bounds;
все UI mutations policy-checked и audited; secret не попадает в
browser/task/log.

В MVP намеренно нет global scan, graph explorer, autonomous AI, prediction и
универсальной identity attribution.

### Этап 3. Analyst Workbench

Нужно:

- universal/faceted search;
- asset/entity card, timeline и evidence drawer;
- case workspace, notes, hypotheses и saved queries;
- Neo4j/search materializers и policy-filtered query/graph gateways как
  rebuildable projections над PostgreSQL source of truth;
- bounded temporal graph и merge/unmerge review;
- watchlists, findings и draft reports.

**Exit gate:** каждый fact/edge раскрывается до evidence; case переживает
restart; graph/search/cache/export не выдают cross-tenant/case данные;
projection rebuild даёт совпадающие counts/root.

### Этап 4. Governance и Administration

Backend enforcement policies/budgets/entitlements/retention уже обязателен на
этапах 0–1. Здесь строится его administration UI, review и lifecycle.

Нужно:

- users/groups/roles, capability- и context-scoped authority;
- policies, budgets, entitlements, retention/legal hold и audit explorer;
- source profiles, fixtures, mapping review, replay, canary activation и
  rollback reviewed adapter-а;
- model/template registry и break-glass/incident review;
- public allowlisted Telegram connector — только как обычный governed source
  после entitlement/privacy gate; private chats сюда не входят;
- hardened RTF pipeline обязателен до активации ЕДРСР; остальные
  RTF/XLSX/ZIP adapters могут оставаться optional.

**Exit gate:** tenant admin выполняет штатное администрирование через UI;
критические действия соблюдают SoD; secret нельзя прочитать обратно; source
canary активируется и откатывается без shell; audit explorer подтверждает
actor/purpose/case/decision/receipt.

### Этап 5. Authorized inventory и sovereignty

Нужно:

- campaign scheduler и bitemporal host/service/certificate inventory;
- versioned fingerprints, dedupe и change detection;
- safe vulnerability/advisory enrichment;
- ASN/DNS/TLS/hosting/vendor/jurisdiction evidence;
- map, dependency graph и versioned sovereignty methodology.

**Exit gate:** текущий asset state отвечает без нового scan; active probing
ограничен owned scope либо explicit owner/contractual authorization с exact
RoE — одного contract field недостаточно; revoke/opt-out/rate/kill switch
доказаны end-to-end; location/jurisdiction выводы показывают freshness,
confidence и caveats.

### Этап 6. Read-only Oracle

Нужно:

- case-scoped chat и authorized search/graph retrieval;
- evidence-ranked context, citations и abstention;
- prompt-injection, DLP и cross-tenant evaluation corpus;
- classification/jurisdiction routing, DPA/data residency, explicit
  no-training/retention terms, encryption и provider outage/fallback;
- запрет отправки raw/masked restricted evidence неподходящему provider
  endpoint;
- model/provider registry, cost budget и answer audit;
- только typed read tools и `propose_plan`.

**Exit gate:** каждый factual claim поддержан разрешённым evidence и citation;
при недостаточной опоре Oracle abstains; Oracle не видит masked/foreign data,
не имеет прямого shell/scanner/Redis/Neo4j/secret доступа, provider route
проходит data-classification policy и proposal не исполняется.

### Этап 7. Alerts, reports, incidents и calibrated risk

Нужно:

- rule/watchlist engine и notification inbox;
- reproducible report builder и governed exports;
- operational/source/policy/security/data-quality incident lifecycle;
- explainable likelihood/impact и attack-path hypotheses;
- shadow mode, backtesting, calibration, drift и model rollback.

**Exit gate:** report воспроизводится по snapshot/digest; incident проходит
`detect → close` без CLI; prediction отделена от фактов, имеет model/data
version, confidence и заранее утверждённые calibration thresholds.

### Этап 8. Production hardening

Это финальная интегрированная проверка controls, обязательных уже на этапах
0–7, а не перенос безопасности «на потом».

Нужно:

- HA, backups, restore/DR drills и capacity/load/chaos tests;
- rotation/revocation drills для KMS leases и Vault SecretRef/SessionRef;
- WORM/SIEM audit export, signed images, SBOM и provenance;
- distributed kill switches, budgets и break-glass workflow;
- threat model, SAST/DAST/dependency scan, penetration/privacy/legal review;
- WCAG/browser acceptance, on-call, runbooks и error budgets;
- durability checks для acknowledged observations/evidence/audit/manifests и
  bounded rebuild Neo4j/search projections.

**Exit gate:** pre-release soak соблюдает candidate latency/durability SLI
не менее 14 последовательных суток на representative workload/capacity
profile и минимум двух deployments; monthly availability объявляется
достигнутой только после отдельного непрерывного production window `≥30`
суток. Maintenance/exclusions заранее объявлены, error budget не исчерпан.
Restore,
revoke, kill-switch, incident и provider-outage drills пройдены; skipped tests
имеют owner/reason/expiry; критические security/privacy findings закрыты.
Production targets требуют HA tier: текущий single-host профиль им не
соответствует и не называется HA production.

### Этап 9. Опциональные high-risk domains

- private/non-public Telegram sources — только после
  entitlement/account/session/privacy plane; public allowlisted connector
  проходит обычный source gate этапа 4;
- OCR и прочие RTF/XLSX/ZIP sources — после sandbox и benchmark; исключение:
  hardened RTF path для ЕДРСР является обязательной source dependency этапа 4;
- GEOINT — после AOI/license/model baseline;
- OT/ICS/медицина/БПЛА — passive-first и отдельный safety approval;
- case-bound identity correlation/DFIR — restricted enclave, dual approval,
  human review и restricted export.

Эти domains не блокируют готовность основного интерфейса и не должны расширять
права обычного analyst/operator.

## 24. Правовые и safety-границы CVEG-подобного продукта

1. «Глобальное сканирование» в product language означает **authorized external
   attack-surface management**. Нужны exact scope, proof/RoE, methods, ports,
   rate, exclusions, time window, expiry, opt-out и kill switch.
2. Чужая глобальная инфраструктура исследуется через lawfully acquired
   licensed или иначе явно permitted passive datasets. Active probing
   допустим только после jurisdiction-specific legal
   review и explicit owner/contractual authorization с точным RoE; public
   routability или наличие open data не являются consent.
3. «Отсутствие публичной авторизации» означает отсутствие public signup и
   public data plane, но не отсутствие authentication: обязательны OIDC, MFA,
   RBAC/ABAC, session revocation и audit.
4. «Деанонимизация» заменяется на **case-bound identity
   resolution/attribution review**. Нет универсальной кнопки поиска личности;
   один IP/email/username/CDN не является доказательством.
5. Predictions — versioned hypotheses с confidence/backtest, а не уверенные
   утверждения о будущем и не инструкции по эксплуатации.
6. Геолокация edge, ASN owner, corporate jurisdiction, data processor и
   физическое место хранения — разные факты с независимыми evidence.
7. OT/ICS, медицина и физические системы — passive-first; изменение состояния,
   exploitation и unsafe protocol actions запрещены.
8. Breach-derived archives, доксинг-боты и credential marketplaces остаются
   `DENY/QUARANTINE`; forensic exception — только case-bound с chain of custody.

### 24.1. Явные non-goals

- indiscriminate Internet scanning;
- exploit execution и автоматическое развитие атаки;
- обход CAPTCHA/blocking через скрытую смену proxy/account/identity;
- raw Cypher/SQL/shell/arbitrary URL/module/template из UI или LLM;
- secret/cookie/P12/OTP в task, Redis, browser, logs или audit;
- definitive attribution по одному correlation signal;
- autonomous legal/enforcement decision;
- training на raw credentials, private chats или unfiltered PII;
- обещания «real-time whole Internet», «zero false positives» или
  гарантированного прогноза без измеримого доказательства.

## 25. Candidate SLO и release gates

До фиксации workload profile это цели для benchmark, а не уже достигнутые
SLO. Production targets применимы только к HA tier; single-host profile им не
соответствует.

| SLI | Beta target | Production target |
| --- | ---: | ---: |
| Core UI/API monthly availability | `≥ 99.5%` | `≥ 99.9%` |
| Local policy admission p95 | `≤ 750 ms` | `≤ 500 ms` |
| UI task-state propagation p95 | `≤ 10 s` | `≤ 5 s` |
| Observation → searchable fact freshness p95 | `≤ 5 min` | `≤ 2 min` для согласованного объёма |
| Faceted search p95 | `≤ 3 s` | `≤ 2 s` |
| Bounded graph expansion p95 | `≤ 5 s` | `≤ 3 s` для `≤500` nodes/`≤2` hops |
| Normal task cancel p99 / hard maximum | `≤60 s / ≤120 s` | `≤30 s / ≤60 s` |
| Emergency scanner kill + egress deny p99 / hard maximum | `≤10 s / ≤15 s` | `≤5 s / ≤10 s` |
| Session/policy/lease revoke propagation p99 / hard maximum | `≤30 s / ≤60 s` | `≤10 s / ≤30 s` |
| Scope opt-out propagation p99 / hard maximum | `≤60 s / ≤120 s` | `≤30 s / ≤60 s` |
| Audit export lag p95 | `≤ 120 s` | `≤ 60 s` |
| Recoverable non-safety control metadata RPO / RTO | `≤15 min / ≤2 h` | `≤5 min / ≤60 min` |
| ACK authorization/approval/lease-consume/budget/audit ledger RPO / RTO | `RPO=0 / ≤2 h` | `RPO=0 / ≤60 min` |
| ACK RawObservation/evidence/export manifest RPO / RTO | `RPO=0 / ≤4 h` | `RPO=0 / ≤2 h` после restore drill |
| Rebuildable Neo4j/search projection recovery | `≤4 h` | `≤2 h` для согласованного объёма |

`RPO=0` начинается только после durable commit receipt в объявленном failure
domain; production receipt требует replicated/quorum commit. До receipt
операция считается не принятой и безопасно retried/denied.

Security и tenant isolation являются release gates, а не усредняемыми SLO:

- любой доказанный cross-tenant disclosure или unauthorized execution —
  `Sev-1 / NO-GO`;
- знаменатель high-risk операций определяется versioned capability catalog
  раздела 22.3; 100% mutations/exports/policy decisions/AI proposals имеют
  actor/purpose/case/audit receipt, атомарный с их durable state через DB
  transaction/outbox; sensitive read сначала durably append-ит audit receipt
  и только затем выдаёт ответ, fail-closed при недоступности audit;
- emergency kill, egress deny, revoke и opt-out проходят в 100% испытаний до
  hard maximum; watchdog при нарушении deadline переводит egress fail-closed;
- 100% отображаемых factual claims и graph edges имеют allowed evidence либо
  явно помечены как inference/hypothesis;
- evidence hash verification проходит для каждого экспортируемого artifact;
- auto-merge thresholds калибруются отдельно по юрисдикциям; ambiguous pairs
  идут в review;
- Oracle factual claims имеют citations либо abstention; eval thresholds
  фиксируются до release;
- backup считается существующим только после успешного restore test;
  checksum, object versioning/replication и отдельная durability
  RawObservation/evidence/audit/export manifest доказаны;
- promotion evidence содержит workload profile, 14-дневный pre-release
  soak, отдельное `≥30`-дневное окно для monthly availability, error budget,
  два deployments и reason/owner/expiry каждого skipped test.

## 26. Итоговый Definition of Done

Интерфейс и платформа готовы к штатной эксплуатации, когда одновременно:

- source profile/entitlement/fixtures/mapping review/replay/activation
  reviewed adapter-а, job lifecycle, approvals, challenge/DLQ handling,
  search, graph analysis, entity review, Oracle, reports/exports, incidents,
  users/policies/budgets и audit выполняются через UI/versioned API; новый
  executable adapter поступает только через version-controlled CI/security
  review, а не загружается из UI;
- сквозной путь
  `case → authorization → run → RawObservation → mapping → fact/graph →
  review → report/export` доказан на production-like fixtures всех пяти
  исходных feeds и хотя бы одном реальном authorized production canary с
  live source, telemetry, audit lineage и наблюдаемыми SLI;
- out-of-scope target технически блокируется в admission и executor;
- retries/cancel/recovery идемпотентны и проверены crash tests;
- каждый fact/edge/report claim открывает evidence и provenance;
- entity merge reversible, high-risk decisions проходят human review;
- durable state переживает restart, projection rebuild и disaster restore;
- tenant/privacy/export negative tests, load benchmark, dashboards, alerts,
  runbooks, rollback и owner присутствуют;
- CLI не нужен для ежедневной работы и остаётся только контролируемым
  break-glass механизмом.

До выполнения этих условий наличие красивого dashboard, Docker image, API
contract или зелёного unit-suite не считается полноценным продуктом.

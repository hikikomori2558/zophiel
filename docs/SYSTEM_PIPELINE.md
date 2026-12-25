# Zophiel: полный конвейер — от источника до критерия оценки

Дата: 2026-10-10. Это описание ЖИВОЙ системы: каждый процесс, его расписание,
входы/выходы и критерий качества. Машины: **debian** (прод, 12 ядер),
**Mac** (эксперименты/MPS), **vsp/ubuntu24** (независимый верификатор, через Tor).

---

## УРОВЕНЬ 0. Источники (90 активных)

| Семейство | N | Примеры (реальные URL) | Кто собирает |
|---|---|---|---|
| Блоги вендоров/лабораторий (RSS) | ~30 | bleepingcomputer.com/feed, research.checkpoint.com/feed, unit42.paloaltonetworks.com/feed, talosintelligence.com/rss, portswigger.net/research/rss, krebsonsecurity.com/feed, securelist.com/feed, welivesecurity, wiz.io/blog/rss, zdi-blog, watchtowr, thedfirreport, sans-isc, schneier | maintain-цикл (rss.py) + collector |
| GitHub-ленты (Atom) | 5 | exploitdb/commits, github/advisory-database/commits, metasploit-framework/commits, nuclei-templates/commits, PoC-in-GitHub/commits | maintain-цикл |
| Mastodon-теги (RSS) | 8 | mastodon.social/tags/{cve,exploit,ransomware,threatintel,zeroday,infosec,appsec,bugbounty}.rss | maintain-цикл |
| Reddit-сабы (Atom) | 9 | reddit.com/r/{netsec,blueteamsec,Malware,cybersecurity,ThreatIntelligence,ReverseEngineering,dfir,osint}/.rss | zophiel-collector (camoufox-уровень: TLS-фингерпринт-стена) |
| Twitter/X-хендлы | 14 | x.com/{CVEnew,Unit42_Intel,Volexity,GreyNoiseIO,horizon3attack,hasherezade,MalwareTechBlog,taviso,halvarflake,sirdarckcat,SwiftOnSecurity,CISAGov,TheDFIRReport,unit42} | twitter_watch (nitter-ротация + socks-фолбэк) |
| Aggregator-фильтры | 4 | hnrss.org?q=security, lobste.rs/t/security, seclists.org/{fulldisclosure,oss-sec}, simonwillison | maintain + collector |
| Прочее | 3 | arxiv-cs-cr (API), hacker-news (API), CISA advisories all.xml | maintain-цикл |

Критерий источника: `last_status='ok'`, error_count=0; больные (ошибки/0 items)
автоматически попадают в профили коллектора на лечение.

## УРОВЕНЬ 1. Сбор (три механизма)

### 1.1 maintain-цикл (каждые 2ч, :00)
`maintain.py` → parity_test (CP-A4) → run_collector → embed → cleanup_semantic
→ novelty → fetch_telemetry → enrich → detector → trends → novelty_in_class →
hot_watch → llm_triage → digests. RSS через aiohttp: conditional GET
(ETag/Last-Modified), redirect-политика, лимиты тела.

### 1.2 zophiel-collector (каждые 2ч, :05)
Профили 66 источников → RegionalSourceWorker (conditional GET, детекция
CAPTCHA/Cloudflare-челленджей с парковкой) → **лестница мутаций** per-source
(состояние в `config/parsing_state.json`):
- уровень 0 `direct` — обычный fetch;
- уровень 1 `proxy` — xray SOCKS5 (127.0.0.1:20170);
- уровень 2 `camoufox` — антидетект-браузер из пула (порты 64501/64502,
  свежий отпечаток на запрос);
- уровень 3 `camoufox+captcha` — + решатель (ddddocr локально / Boterdrop
  :64503 для Turnstile/cf_clearance/AWS-WAF/reCAPTCHA v3).
Челлендж → эскалация; 20 успехов подряд → деэскалация. Источник лечения:
статусы ok/etag пишутся обратно в zophiel.db.

### 1.3 twitter_watch (каждые 2ч, :15)
nitter-инстансы с живого списка status.d420.de (rss:true) → пути /h/rss и
/@h/rss → напрямую и через xray → feedparser → items. Хендлы:
`zophiel-collector/config/twitter_watch.json` (15 исследователей/ботов).

### 1.4 Пул camoufox (менеджер каждые 5 мин)
2 контейнера host-net; правила менеджера: не healthy → рестарт; память
>850МБ → рестарт; возраст >4ч и >300 запросов → плановая мутация отпечатка
(новый seed). Телеметрия (память/аптайм/успехи/латентность/seed) пишется в
`camoufox_pool_telemetry.jsonl` — накопление датасета для будущей модели
ротации (заморожено до CP-A5).

## УРОВЕНЬ 2. Обработка каждого item

1. **Дедуп**: уровень 1 — guid (url_norm / sha256); уровень 2 — title_hash;
   кластеризация: source_count = число независимых источников (сигнал 3.2.2).
2. **Префильтр**: keyword include/exclude (config/keywords.yaml).
3. **Эмбеддинг**: bge-small-en-v1.5 (finetuned), float16 в items.vector.
4. **Новизна**: novelty (эмбеддинг-дистанция к истории), novelty_lex (OOV против
   словаря 90д), novelty_in_class (внутри класса).

Текущее покрытие: 228 406 items, из них с вектором ~86%.

## УРОВЕНЬ 3. Данные-факты (объективные эталоны)

- **KEV**: cve_facts.kev_date (CISA каталог, 1 734 записи) — эталон для модели 2.
- **EPSS-история**: epss_history.db, 121.2 млн строк / 367 дней; крон-догон
  каждые 2ч (:45). Эталон и фичи модели 2.
- **ThreatFox**: IOC→CVE пометки в cve_facts (сигнал редкий).
- **cwe_labels**: 321 898 CVE→класс (CWE-маппинг) — объективный эталон
  CVE-меток для модели 1 (с оговоркой о дрейфе конструкта, см. декабрь).

## УРОВЕНЬ 4. Модели и анализ

### 4.1 Модель 1 — классификатор фид-items (v7, scope=feed)
- Что: BigMLP-512, 3 класса (INF/TB/TR), обучена на 8 141 CVE-linked
  дистанционной разметке; gold-бенчмарк 200 (заморожен).
- Прод: `classify.py` → mlp_v7_feed; **R-CVE**: item с резолвимым CVE получает
  класс из CWE-маппинга (объектив), модель — только для non-CVE.
- **CP-A2 абстенция** (вшита): conf<0.66 → `low_confidence`, авто-решения
  запрещены (trend_engine соблюдает). Калибровка: CVE-items acc 0.761 @ cov 0.56.
- Известное ограничение: на non-CVE уверенность анти-коррелирована с
  правильностью — поэтому авто-участие только через объектив R-CVE.

### 4.2 Модель 2 — прогноз KEV (v2/v2b)
- Признаки: траектория EPSS 30д + CVSS-вектор + CWE + возраст + threatfox (67).
- Гейт CP-A3 (цепь): recall@100 не бьёт baseline ΔEPSS30 с CI → **вердикт
  FAIL**: ранжировщик = АННОТАЦИЯ, hot_feed отключён (ALERTING_ENABLED=False).
- Каждый прогон пишет **всех** кандидатов в `cands_log` (point-in-time,
  ~24 620/прогон, сейчас 279 120) — набор данных плана B (R8).
- GRU-2b: аннотация только (honest rolling не проводился).

### 4.3 LLM-триаж (слепой)
Каждые 2ч (:10): пакеты алертов → LLM вердикты (is_novel_idea, confidence) →
hash-chain (append-only). Кросс-проверка — CP-A5 (декабрь: ≥2/3 направлений
precision ≥50% при n≥10).

### 4.4 Планируемая микросеть (план B, CP-B0 предрегистрирован)
Кандидаты из cands_log → метка «подтверждение за 30д» (tier-1 / KEV /
≥3 первоисточника) → 16 признаков → 16-32-16-1 сеть. Гейт D0: ≥200/200
позитивов/негативов; иначе остаётся baseline (правило/LR).

## УРОВЕНЬ 5. Доставка

- **TG-бот** (systemd zophiel-tgbot): /status /report /alerts /detail /watch
  /hot /search; owner-only.
- **morning_digest** — утренняя сводка; **webui** (:8080) — просмотр.
- hot_feed (PRE-EXPLOITED топ) — ОТКЛЮЧЁН решением CP-A3 до пересдачи гейта.

## УРОВЕНЬ 6. Контроль честности (уникальный контур)

| Контур | Что делает | Расписание |
|---|---|---|
| hash-chain (llm_triage) | append-only журнал: триаж, prereg, eval_log, арбитражи, протоколы | каждая запись |
| witness-push | пуш цепи в GitHub | :30 */2 |
| check_witness | verify + свежесть пуша → TG-алерт | :20 почасово |
| vsp-верификатор | независимый пересчёт хэшей + tip-continuity (анти-пересборка) | :17 почасово; снапшот :23 |
| parity_test (CP-A4) | FEATS/age-cap/артефакт+изотоника train↔prod | каждые 2ч в maintain |
| retrain_cycle | дист→кандидат→cleaned-eval→same-set гейт→деплой/откат→в цепь | Вс 04:07 (автодеплой ОТКЛЮЧЁН: метка AGREEMENT до E1) |
| cleanlab | флаг подозрительных кворум-меток → арбитраж H | на каждой разметке |
| DS-абстенция | max-prob<0.5 → UNK (P=0.76) | в протоколе v2.2 |

## УРОВЕНЬ 7. Критерии оценивания (зафиксированы prereg в цепи)

- **CP-A1** эталон E1: 297 items (127 CVE объективно + 170 non-CVE кворум
  3 проходов), κ требования ≥0.6 — **CLOSED** (κ: A-B 0.715, A-C 0.732, B-C
  0.905; арбитраж 4/4 решён агентом с grounding, записан).
- **CP-A2** абстенция: FAIL (acc@cov=0.349) → применён fail-path (порог 0.66,
  top-2 low-confidence, trend_engine без авто).
- **CP-A3** модель 2: FAIL recall-гейта → ранжировщик в аннотации; lead-подгейт
  PASS (медиана 31д, p10 10д).
- **CP-A5** (идёт): кросс-проверка триажа ≥30 пакетов, согласие ≥0.75, κ≥0.5.
- **CP-A6** (недели 3-4): scorecard источников — relevance ≥0.70, PSI ≤0.25.
- **CP-A7** (недели 3-6): ≤10 алертов/день, precision потока ≥0.50 на ≥100 меток.
- **CP-A8** (2 недели): «показал первым или одновременно» в ≥30% против твоего
  ручного чтения tl;dr sec / KEV / r/netsec.
- **CP-A9** (декабрь): ≥2/3 направлений precision ≥50%, n≥10; продление до
  31.03.2027. Срезы по corpus_epoch (e0/e1/e2, правила зафиксированы в цепи).

## Стоп-условия (активны)

- CP-A1 дважды без κ≥0.6 → модель 1 только на CVE-домене.
- CP-A3 не бьёт baseline → правила без нейросетей (СЕЙЧАС: ранжировщик в
  аннотации — исполнено).
- План B: нет данных к 31.12 → сеть не строится; дважды не бьёт baseline →
  закрыть; утечка → релиз отменить.
- Заморозка R10: новые источники/модели/парсеры запрещены до CP-A0..A5
  (багфиксы и CP-инструменты разрешены).

# План: Микро-нейросети для Zophiel (полный цикл данных → обучение → прод)

Методология: одна модель за раз. От данных до прода — без перескоков.
Каждая фаза имеет жёсткие ворота качества. Не прошли ворота — не идём дальше.

**Главный принцип:** качество данных определяет потолок точности модели.
Мусор на входе — мусор на выходе, независимо от архитектуры.
Каждая запись в датасете обязана быть верифицируемой: источник, дата, метод разметки, уверенность.

**Второй принцип (соразмерность):** ширина данных должна соответствовать размеру модели.
Модели на 75-132K параметров ограничены **глубиной** (объём на класс) и **чистотой
временной структуры**, а не **шириной** охвата источников. 77 источников оправданы
для LLM-масштаба; для микро-сетей большинство из них добавляют разнообразие в
уже избыточно представленные классы, не решая реальный дефицит.

---

## Фаза -1: Соразмерность — что реально ограничивает качество

### Перед сбором данных: какая нехватка закрывается каким источником

**Текущее распределение классов (факт, не план):**

| Класс | Примеров (holdout) | Дефицит | Что реально нужно |
|---|---|---|---|
| ai_agent_trust | ~1 932 | НЕТ — доминирует | Ничего, уже избыточно |
| trust_boundary | ~933 | НЕТ | Ничего |
| hardware_firmware | ~172 | СРЕДНИЙ | +200-300 примеров |
| supply_chain | ~52 | СЕРЬЁЗНЫЙ | +250-450 примеров |
| identity_auth | ~64 | СЕРЬЁЗНЫЙ | +250-450 примеров |
| parsing_differential | ~4 (!) | КАТАСТРОФИЧЕСКИЙ | +300-500 примеров |
| protocol_confusion | ~20 | КАТАСТРОФИЧЕСКИЙ | +300-500 примеров |

**Вывод до старта:** parsing_differential и protocol_confusion — это
не проблема нехватки источников, а **проблема таксономии**. Даже если все
77 источников дадут по 5 примеров на каждый из этих классов — это 385 примеров.
При этом G0-12 (≥3 источника на класс) уже сейчас выполняется тремя источниками.

**Что реально решает проблему слабых классов:**

| Решение | Что делает | Для каких классов |
|---|---|---|
| **Схлопывание таксономии** | 7 классов → 4-5 более крупных (parsing_differential + protocol_confusion → "technical_boundary_confusion") | Для классов с n<120 |
| **Дифференцированная архитектура** | Общий head (132K) для больших классов; отдельный мелкий head (10-20K) + сильная регуляризация для редких | Для классов с n<300 |
| **Focal loss + class weighting** | Каждому классу вес обратно пропорционален частоте | Для ВСЕХ классов |
| **Точечные источники** | Не все 77, а 5-10 источников, которые ПОДТВЕРЖДЁННО дают parsing_differential/protocol_confusion | Только для дефицитных классов |

**Таблица: источник → какую нехватку он закрывает (заполнить ДО волны 1)**

| Источник | parsing_diff | protocol_conf | identity_auth | supply_chain | hardware_fw | EPSS-траектории | Вердикт |
|---|---|---|---|---|---|---|---|
| MITRE ATT&CK | ? | ? | ? | ? | ? | — | |
| MITRE CAPEC | ? | ? | ? | ? | ? | — | |
| NVD API | — | — | — | — | — | — | Только CVSS/CPE (не классификация) |
| CISA KEV | — | — | — | — | — | ✅ | Только для модели 2 |
| Project Zero | ✅✅ | ✅✅ | — | — | ✅ | — | КРИТИЧНЫЙ для слабых классов |
| PortSwigger | ✅✅ | ✅ | — | — | — | — | КРИТИЧНЫЙ для parsing_differential |
| Trail of Bits | — | ✅ | ✅ | ✅✅ | — | — | КРИТИЧНЫЙ для supply_chain |
| DFIR Report | — | — | ✅✅ | ✅ | — | — | КРИТИЧНЫЙ для identity_auth |
| SpecterOps | — | — | ✅✅ | — | — | — | КРИТИЧНЫЙ для identity_auth |
| Talos | — | — | — | — | ✅✅ | — | КРИТИЧНЫЙ для hardware_firmware |
| Positive Tech | — | — | — | — | ✅✅ | — | КРИТИЧНЫЙ для ICS/SCADA |
| abuse.ch (E) | — | — | — | — | — | ✅✅ | Только для модели 2 |
| ... остальные 65 | — | — | — | — | — | — | РЕЗАТЬ ХВОСТ если не закрывают дефицит |

**Правило обрезки:** если после заполнения таблицы окажется, что источники
40-77 не закрывают ни один дефицит (не дают parsing_differential, protocol_confusion,
identity_auth, supply_chain, hardware_firmware, EPSS-траектории) — **не подключать их**.
Сократить с 77 до 15-25 источников, которые закрывают реальные нехватки.
«Широта ради цифры 77» — это оптимизация не под то измерение.

### Схлопывание таксономии (решение для слабых классов)

**Текущая 7-классная таксономия → MLP-оптимизированная 4-классная:**

| MLP-класс (4) | Из текущих (7) | Примеры (holdout) | Причина слияния |
|---|---|---|---|
| **ai_agent_trust** | ai_agent_trust | ~1 932 | Достаточно объёмно, оставить |
| **trust_boundary** | trust_boundary | ~933 | Достаточно |
| **technical_boundary** | parsing_differential + protocol_confusion | 4 + 20 = **24** → надо +276 | Эксперты сами путают: оба — про границу доверия в протоколах/парсерах |
| **infrastructure** | hardware_firmware + supply_chain + identity_auth | 172 + 52 + 64 = **288** → надо +12 | Все три — про уязвимости инфраструктуры (вендор/сеть/идентичность) |

**Результат:**
- Было: 7 классов, минимальный n=4 → невозможно обучить
- Стало: 4 класса, минимальный n=24 → +276 примеров через 5-10 точечных источников → реально

**Для исходной 7-классной таксономии:** оставить как метаданные (не для MLP,
а для LLM-триажа и emerging-анализа, где каждый класс полезен отдельно).

### Дифференцированная архитектура MLP

```
Вместо одного 132K-модели на 7 классов:

Вариант A: одна модель на 4 класса (схлопнутая таксономия)
  Input (384d) → Linear(384,192) → ReLU → Dropout(0.3) → Linear(192, 4)
  Параметров: 384×192 + 192×4 ≈ 74K (почти вдвое меньше — меньше переобучение)

Вариант B: два head (если 4-классная таксономия теряет важную информацию)
  Общий trunk: 384 → 128 → ReLU → Dropout(0.4)  [~50K параметров]
  Head 1 (модель 1a): 128 → 2 (ai_agent vs trust_boundary)  [~256 парам]
  Head 2 (модель 1b): 128 → 2 (technical_boundary vs infrastructure)  [~256 парам]
  Итого: ~50K + два head

Вариант C (самый простой, рекомендуемый):
  Одна модель на 4 класса, 74K параметров, focal loss γ=2.0, class_weight=inverse_freq
  + strong augmentation редких классов (paraphrase + synonym replacement)
```

**Выбор варианта — по результатам абляции на Mac (Фаза 1).**

---

## Фаза 0: ПЫЛЕСОС данных — сбор, верификация, разметка

**Длительность:** до полного удовлетворения качеством. Не переходим к обучению пока ВСЕ ворота не пройдены.
**Принцип:** лучше 50K кристально чистых записей, чем 500K с 20% шума.

### 0.1 Карта верифицированных источников (что пылесосим)

#### Уровень A: Государственные / Официальные (максимальная достоверность)

| Источник | API/URL | Что даёт | Формат | Обновление | Верификация |
|---|---|---|---|---|---|
| **CISA KEV** | JSON feed | CVE + дата эксплуатации + вендор + продукт | JSON | Ежедневно | Гос. источник США |
| **NIST NVD** | API v2 (api.nvd.nist.gov) | CVSS v3/v4, CWE, CPE, описание, ссылки | JSON REST | 2ч | Национальный институт стандартов |
| **CISA Advisories** | RSS + PDF | ICS advisories, AA-серии, конкретные эксплойты | XML/PDF | Ежедневно | Гос. CERT США |
| **EU ENISA** | API / CSV | European advisories, threat landscape | CSV | Ежемесячно | Агентство ЕС по кибербезопасности |
| **UK NCSC** | RSS | UK advisories, guidance | XML | Ежедневно | Национальный CERT UK |
| **JVN (Japan)** | RSS + API (jvndb.jvn.jp) | Японские advisories,Verified CVE | XML/JSON | Ежедневно | JPCERT/CC — национальный CERT Японии |
| **CERT-FR** | RSS | Французские advisories, CERT-FR | XML | Ежедневно | ANSSI — национальное агентство Франции |
| **BSI / CERT-Bund** | RSS | Немецкие advisories, warnings | XML | Ежедневно | Федеральное ведомство безопасности Германии |
| **CCCS (Канада)** | RSS | Канадские advisories | XML | Ежедневно | Cyber Centre — национальный CERT Канады |
| **AusCERT** | RSS | Австралийские advisories, Oceanic region | XML | Ежедневно | Австралийский национальный CERT |
| **CERT/CC (CMU)** | RSS + API | Координированные disclosure, vulnerability notes | XML/JSON | По мере | Carnegie Mellon — индустриальный стандарт де-факто |
| **MITRE CVE** | GitHub (cveproject/cvelistV5) | Полный список CVE со статусами | JSON (Git) | Реал-тайм | MITRE Corporation |
| **MITRE CWE** | XML/CSV | Taxonomy слабостей, связи CWE→CWE | XML | Ежегодно | MITRE |
| **MITRE ATT&CK** | STIX/TAXII + GitHub | Техники, тактики, процедуры, software | STIX/JSON | Ежеквартально | MITRE, де-факто стандарт |
| **CAPEC** | XML | Common Attack Pattern Enumeration | XML | Версионно | MITRE |
| **OpenSSF / OSS-Fuzz** | API + Git | Верифицированные фаззинг-находки в OSS | JSON | Реал-тайм | OpenSSF (Linux Foundation) |
| **Android Security Bulletin** | RSS + JSON | Официальные Android патчи + CVE | XML/JSON | Ежемесячно | Google — вендор-official |
| **Apple Security Updates** | RSS + JSON | Официальные Apple CVE + патчи | XML/JSON | По мере | Apple — вендор-official |
| **Microsoft MSRC** | API + CVRF | Официальные Microsoft бюллетени | JSON/CVRF | По Patch Tuesday | Microsoft — вендор-official |
| **GitHub Advisory (GHSA)** | GraphQL API | Security advisories с severity, patched versions | GraphQL | Реал-тайм | GitHub, вендор-verified |
| **OSV (Google)** | API v1 | Vulnerability data для экосистем (npm, PyPI, Go...) | JSON REST | Реал-тайм | Google |
| **PyPA Advisory DB** | GitHub (pypa/advisory-database) | Python-специфичные уязвимости | TOML (Git) | Реал-тайм | Python Packaging Authority |

#### Уровень B: Enterprise Research (верифицированные исследования)

| Источник | API/URL | Что даёт | Особенность |
|---|---|---|---|
| **Google Project Zero** | Blog RSS + DB | 0-day research, DB эксплойтов | Каждая запись — ручной ресёрч |
| **PortSwigger Research** | Blog RSS + research archive (portswigger.net/research) | Web-уязвимости, новые классы атак | James Kettle лично + отдельный архив крупных находок |
| **watchTowr Labs** | Blog RSS | Острие: новые exploit techniques, bug bounty | Boutique, часто первыми |
| **Assetnote** | Blog RSS | Attack surface research, novel techniques | Часто первыми на 0-day |
| **Talos Intelligence** | Blog RSS | Malware analysis, vulnerability research | Cisco, enterprise-grade |
| **Unit42 (Palo Alto)** | Blog RSS + Atom | Threat intelligence, malware families | Palo Alto, общий threat landscape |
| **Mandiant Threat Intel Blog** | Blog RSS | Supply chain / APT, state-sponsored | Google/Mandiant, отдельный фокус от Unit42 |
| **Check Point Research** | Blog RSS | Malware, vulnerability, global campaigns | Check Point, enterprise |
| **Tenable Research** | Blog RSS | Vulnerability analysis, disclosure | Tenable, enterprise |
| **Rapid7 Blog** | Blog RSS (отдельно от Metasploit) | Vulnerability research, threat analysis | Rapid7 research, не exploit-модули |
| **SentinelOne Labs** | Blog RSS | Endpoint threats, deep-dive analysis | Enterprise EDR |
| **Securelist (Kaspersky)** | RSS | APT reports, malware analysis | Kaspersky GReAT |
| **WeLiveSecurity (ESET)** | RSS | Malware research, threat trends | ESET research |
| **ZDI (Zero Day Initiative)** | Blog RSS + CVE DB | 0-day disclosures, patched advisories | Trend Micro, bug bounty pioneer |
| **Trail of Bits** | Blog RSS | Cryptography, supply chain security | Audit-grade research |
| **Orange Tsai (DEVCORE)** | Personal blog RSS | Novel web exploitation, boundary bypass | DEVCORE,橙色 — топ-исследователь |
| **NCC Group Research** | Blog RSS | Hardware, crypto, web, diverse research | Global security consultancy |
| **Doyensec** | Blog RSS | Electron/JS security, mobile | Boutique research |
| **Positive Technologies** | Blog RSS | ICS/SCADA, enterprise infrastructure | Сильная школа по промышленным системам |
| **DFIR Report** | RSS | Real incident response cases with IOCs | Actual forensic data |
| **SANS ISC** | RSS + API | Real-time threat detection diaries | SANS, community-verified |
| **Krebs on Security** | RSS | Investigative journalism on breaches | Brian Krebs |
| **Schneier on Security** | RSS | Cryptography, policy, analysis | Bruce Schneier |
| **Simon Willison** | RSS | LLM security, prompt injection, AI agents | Leading AI-security researcher |
| **TLDR Security** | RSS | Curated weekly security newsletter | Community-voted |
| **SpecterOps** | Blog RSS | Identity attacks, AD security | BloodHOUND creators |

#### Уровень C: Bug Bounty / Community-Verified

| Источник | API/URL | Что даёт | Верификация | Фильтр |
|---|---|---|---|---|
| **HackerOne Hacktivity** | API (public disclosures) | Real bug bounty findings | Platform-verified | ТОЛЬКО status=resolved + disclosed + severity confirmed |
| **Bugcrowd Disclosures** | Web scrape | Public bug bounty reports | Platform-verified | ТОЛЬКО resolved + disclosed |
| **Intigriti Blog** | RSS + API | Bug bounty write-ups | Platform-verified | — |
| **YesWeHack Disclosures** | RSS | EU bug bounty findings | Platform-verified | — |
| **Synack Red Team** | Blog RSS | Research publications | Platform-curated | — |
| **Bug Bounty Write-ups (medium)** | RSS aggregation | Community write-ups | Community-voted (claps) | — |
| **Reddit r/bugbounty** | RSS | Community discussions | Upvoted = community-verified | — |
| **Reddit r/netsec** | RSS | Technical security discussions | Moderated + upvoted | — |
| **lobste.rs /security** | RSS | High-quality technical discussions | Invite-only community | — |

**ВАЖНО для уровня C:** HackerOne/Bugcrowd исторически имеют высокую долю
дублей/невалидных/отклонённых репортов. Парсер обязан фильтровать:
`status == "resolved" AND disclosure == "public" AND severity IS NOT NULL`.
Всё остальное — МИНУС источник, не плюс: шум с этого уровня напрямую
разрушает G0-9 (шум-оценка ≤5%).

#### Уровень D: Exploit / Tool Intelligence (для стадии 3-4 lifecycle)

| Источник | API/URL | Что даёт | Проверка | Особый риск |
|---|---|---|---|---|
| **Exploit-DB** | RSS + Git (offensive-security/exploitdb) | PoC/exploit код | Offensive Security curated | Известны нерабочие PoC |
| **Metasploit Framework** | Git (rapid7/metasploit-framework) | Exploit модули с метаданными | Rapid7 curated, tested | Низкий риск (тестированы) |
| **nuclei-templates** | Git (projectdiscovery/nuclei-templates) | Detection rules | ProjectDiscovery curated | Низкий риск |
| **GHSA Linked PoC** | GraphQL (linked references) | PoC привязанные к VERIFIED advisory | GitHub + advisory-verified | Выше качества, чем сырой скрейп |
| **Vulners.com** | API | Агрегатор exploits/advisories | Собственная нормализация | Дедуп на их стороне |
| **packetstormsecurity** | RSS (зеркалим) | Exploits, advisories, tools | 25-летний архив | Аналогично Exploit-DB |

**ОСОБЫЕ ВОРОТА для уровня D (в дополнение к G0-1..G0-12):**

| Ворота | Критерий | Метод |
|---|---|---|
| **GD-1: PoC-валидность** | Запись имеет linked advisory (GHSA/NVD) или curated-source (MSF/nuclei) | Cross-reference lookup |
| **GD-2: Не-троян** | Repo не в списке известных вредоносных PoC-репо; нет binary-payload без source | Статический анализ (строки, URLs, entropy) |
| **GD-3: Metamorphic check** | Репо с 1 star + создано < 7 дней + содержит executable — ФЛАГ | Git metadata analysis |
| **GD-4: Ratio** | Доля записей уровня D в итоговом датасете ≤15% (не захламить curated данные) | COUNT ratio check |

**НЕ ПОДКЛЮЧАЕМ:** PoC-in-GitHub сырой скрейп (известны backdoor-кейсы).
Только привязанные к verified advisory (GHSA Linked PoC path).

#### Уровень E: Telemetry / Scoring (для модели 2)

| Источник | API | Что даёт | Частота | Качество |
|---|---|---|---|---|
| **FIRST EPSS** | REST API (paged) | Exploit Prediction Scoring Score | Ежедневно | Academic-grade (FIRST) |
| **ThreatFox (abuse.ch)** | JSON export | IOC, malware families | Ежедневно | abuse.ch — curated |
| **URLhaus (abuse.ch)** | JSON export | Malware URLs | Ежедневно | abuse.ch — curated |
| **MalwareBazaar (abuse.ch)** | JSON export | Malware samples | Ежедневно | abuse.ch — curated |
| **Feodo Tracker (abuse.ch)** | JSON export | C2 servers | Ежедневно | abuse.ch — curated |
| **SSL Blacklist (abuse.ch)** | JSON export | Malicious JA3 fingerprints | Ежедневно | abuse.ch — curated |
| **CIRCL MISP feeds** | REST API | Structured threat sharing | Реал-тайм | Luxembourg CERT — провенансировано |
| **Malpedia** | API | Malware family attribution, actors | Ежемесячно | Академически курируемый |
| **Shodan Trends** | API (если бюджет) | Internet-exposed services trends | Реал-тайм | Real scan data |
| **Censys** | API (если бюджет) | Certificate + service data | Реал-тайм | Real scan data |

**НЕ ВКЛЮЧАЕМ AlienVault OTX** — краудсорс, разнородное качество, деградирует
G0-9. Если потребуется — отдельное обоснование и собственные ворота.

### 0.2 Процесс пылесоса: каждый источник обрабатывается одинаково

```
Для КАЖДОГО источника:
1. ЗАГРУЗКА: полный доступный архив (не только свежее!)
   - Git clone для git-источников
   - API pagination для REST
   - RSS archive / Wayback Machine для RSS
2. ПАРСИНГ: структурированное извлечение полей
   - title, body, published_at, author
   - CVE-номера (regex: CVE-\d{4}-\d{4,7})
   - CWE-номера (regex: CWE-\d+)
   - CVSS-score (если указан)
   - Vendor, product, version
   - Patch status / availability
   - Exploit indicators (PoC links, weaponization markers)
3. ДЕДУПЛИКАЦИЯ:
   - Уровень 1: title_hash (sha256 normalized title)
   - Уровень 2: URL normalization
   - Уровень 3: semantic (embedding cosine > 0.97)
4. CROSS-REFERENCE: сверка каждого CVE против NVD + KEV + EPSS
   - CVE не существует в NVD? → ФЛАГ "unverified CVE"
   - CVE в KEV? → добавить exploitation_date
   - EPSS-score? → добавить temporal feature
5. КЛАССИФИКАЦИЯ:
   - Автоматическая: weak-regex labels (текущая система)
   - Расширенная: извлечение из MITRE ATT&CK mapping
   - Экспертная: из отчётов уровня B (см. таблицу выше)
6. КАЧЕСТВЕННЫЙ АУДИТ: случайная выборка 50 записей с каждого источника
   - Ручная проверка: правильно ли извлечены поля?
   - Ошибка >5% → чиним парсер → повторная обработка всего источника
```

### 0.3 Экспертная разметка (самый критичный шаг)

**Проблема:** weak-метки (regex) создают ~10% шума. protocol_confusion имеет 20 примеров — катастрофически мало.

**Решение:** берём ВЕРИФИЦИРОВАННЫЕ отчёты и извлекаем классы атак по нашей таксономии.

| Таксономия (наша) | MITRE ATT&CK соответствие | Источники для разметки |
|---|---|---|
| ai_agent_trust | T1566 (Phishing), emerging LLM attacks | Simon Willison, OWASP LLM Top 10, PortSwigger |
| hardware_firmware | T1542 (Bootkit), T1499 | CISA ICS, Talos firmware research |
| identity_auth | T1078 (Valid Accounts), T1110 (Brute Force) | DFIR Report, SpecterOps, CISA AA |
| parsing_differential | T1190 (Exploit Public-Facing App) | PortSwigger, Project Zero |
| protocol_confusion | T1557 (Adversary-in-the-Middle) | Project Zero, Trail of Bits |
| supply_chain | T1195 (Supply Chain Compromise) | SolarWinds postmortems, CISA EO 14028 |
| trust_boundary | T1210 (Exploitation of Remote Services) | Mandiant, Unit42, DFIR |

**Процесс для каждого отчёта:**
```
1. Скачать полный текст (не только RSS summary!)
2. Извлечь: атакованный продукт, технику, CVE, CVSS
3. Смаппить на наш класс таксономии
4. Добавить контекст: какой вендор, какой патч, что было ДО и ПОСЛЕ
5. Метка "confidence": high (enterprise research) / medium (community) / low (blog)
6. Сверить с NVD: существует ли CVE? Совпадает ли CVSS?
7. Добавить в датасет с полным происхождением (provenance)
```

### 0.4 Схема данных (для каждой записи)

```json
{
  "id": "unique_hash",
  "title": "...",
  "body": "...",
  "published_at": "2026-XX-XXTHH:MM:SSZ",
  "source": "portswigger-research",
  "source_tier": "B",
  "source_url": "https://...",
  "author": "James Kettle",
  "cves": ["CVE-2026-XXXXX"],
  "cwes": ["CWE-79"],
  "cvss": 9.8,
  "vendor": "Apache",
  "product": "Struts",
  "patch_available": true,
  "patch_date": "2026-XX-XX",
  "exploitation_observed": true,
  "exploitation_date": "2026-XX-XX",
  "kev_date": "2026-XX-XX",
  "epss_current": 0.95,
  "epss_delta_7d": 0.3,
  "mitre_technique": "T1190",
  "taxonomy_class": "parsing_differential",
  "taxonomy_confidence": "high",
  "taxonomy_source": "manual_from_portswigger",
  "embedding": [0.1, -0.2, ...],  // 384d float16
  "provenance": {
    "fetched_at": "...",
    "parsed_by": "rss_adapter_v3",
    "verified_against": ["NVD", "KEV", "EPSS"],
    "dedup_check": "passed_3_levels",
    "audit_sample": true
  }
}
```

### 0.5 Ворота качества данных (НЕ ОСЛАБЛЯЮТСЯ)

| Ворота | Критерий | Метод проверки | Автоматизируемо |
|---|---|---|---|
| **G0-1: Полнота** | 100% записей имеют title + body + published_at + source | SQL COUNT WHERE IS NULL | ✅ |
| **G0-2: Разметка** | ≥95% записей имеют непустой taxonomy_class | SQL COUNT | ✅ |
| **G0-3: Сбалансированность** | Минимальный класс ≥100 примеров ПОСЛЕ oversampling | Гистограмма по классам | ✅ |
| **G0-4: Дедупликация** | 0 дубликатов title_hash ВНУТРИ train; 0 пересечений train/val | SQL GROUP BY HAVING COUNT>1 | ✅ |
| **G0-5: Temporal split** | max(published_at в train) < min(published_at в val) | SQL MAX/MIN | ✅ |
| **G0-6: CVE-валидность** | 100% CVE-номеров существуют в NVD или cvelist | Cross-reference lookup | ✅ |
| **G0-7: EPSS-валидность** | 100% EPSS ∈ [0,1]; epss_delta_7d согласован с epss_current | MIN/MAX + consistency check | ✅ |
| **G0-8: Ручной аудит** | 50 случайных записей с КАЖДОГО источника → ≥95% корректно размечены | Ручная выборка | ❌ (вручную) |
| **G0-9: Шум-оценка** | Доля false-positive labels (regex vs manual) ≤5% | Stratified sample 200 записей | ❌ (вручную) |
| **G0-10: Provenance** | 100% записей имеют заполненное provenance (source, fetched_at, parsed_by) | SQL COUNT | ✅ |
| **G0-11: Cross-consistency** | CVE с kev_date → обязательно exploitation_observed=true | SQL WHERE kev IS NOT NULL AND exploit=false | ✅ |
| **G0-12: Coverage** | Каждый класс покрыт ≥3 источниками A/B **И** ≥300 размеченных примеров на класс (после схлопывания таксономии до 4 классов, см. Фаза -1) | Матрица class×source + COUNT | ✅ |
| **G0-13: Capacity check** | Если min-class < 300 → НЕ запускать 132K модель на полной таксономии; использовать схлопнутую 4-классную (74K) или дифференцированный head | SQL COUNT per class | ✅ |

**Любое ворота не пройдено → чиним данные → перепроверяем ВСЕ 12 ворот заново.**

### 0.7 Методология подключения источников: ПОСЛЕДОВАТЕЛЬНО, не параллельно

**Правило:** один источник подключается → проходит ВСЕ 12 ворот (G0-1..G0-12) →
только потом следующий. НЕ подключаем все 100+ источников параллельно —
аудит останется «на потом» для источников 60-82 и никогда не будет сделан.

```
┌─────────────────────────────────────────────────────────┐
│  Источник #1 (например, MITRE ATT&CK)                    │
│    → Скачиваем → Парсим → Дедуплицируем → Кросс-сверяем │
│    → G0-1..G0-7 (автоматические) ✅/❌                   │
│    → G0-8 (ручной аудит 50 записей) ✅/❌                 │
│    → G0-9 (шум-оценка, если есть labels) ✅/❌            │
│    → G0-10..G0-12 (provenance, consistency, coverage)   │
│    → ВСЕ ✅ → Источник #1 принят → Источник #2           │
│    → ЛЮБОЕ ❌ → Чиним источник #1 → Перепроверяем ВСЕ    │
└─────────────────────────────────────────────────────────┘
```

**Приоритет подключения** (максимум данных для модели 1 как можно раньше):

| Волна | Источники | Обоснование |
|---|---|---|
| 1 | MITRE ATT&CK + CWE + CAPEC | Ядро таксономии — без них разметка невозможна |
| 2 | NVD API | CVSS/CWE/CPE для каждого CVE — кросс-сверка |
| 3 | CISA KEV + Advisories | Supervised labels для модели 2 |
| 4 | GHSA + OSV + PyPA | Экосистемные уязвимости (structured) |
| 5 | Project Zero + PortSwigger + ZDI | Топ-quality research для таксономии |
| 6 | Talos + Unit42 + Mandiant + CheckPoint | Enterprise APT/malware research |
| 7 | DFIR + SpecterOps + watchTowr + Assetnote | Incident forensics + острие |
| 8 | Вендор-бюллетени (MSRC, Apple, Android) | Официальные CVE+патчи |
| 9 | Национальные CERT (JVN, CERT-FR, BSI, CCCS, AusCERT, CERT/CC) | Географическое покрытие |
| 10 | Bug bounty (H1 resolved+disclosed, Bugcrowd) | С фильтром, см. выше |
| 11 | Exploit/tool (Exploit-DB, MSF, nuclei, GHSA-linked-PoC, Vulners) | С воротами GD-1..GD-4 |
| 12 | Telemetry (EPSS, abuse.ch全家, CIRCL MISP, Malpedia) | Для модели 2 |
| 13 | Community (Reddit, lobsters, blogs) | Только после всех A+B |

### 0.9 Аудит аудитора: защита от предвзятости и дрейфа внимания

**Проблема:** ты пишешь парсер, ты пишешь тест, ты же делаешь ручной аудит.
Это структурно то же, что уже поймали на agent'е (циркулярная валидация) —
только здесь некому поймать твою собственную усталость на источнике №70.

**Решение: три механизма самопроверки**

| Механизм | Что делает | Частота |
|---|---|---|
| **Слепая пере-аудит** | Каждая 5-я волна: переаудировать один случайный УЖЕ принятый источник. Не смотреть первый результат до завершения. Сравнить: если расхождение >10% → дрейф внимания, все волне с 5-шаговой дистанции назад пересмотреть | Волны 5, 10, 15 |
| **Смещённая выборка** | В ручной аудит включать 20% записей, которые парсер ПОМЕТИЛ как "подозрительные" (низкий confidence, конфликтующие метки) — не только случайные. Иначе аудит проверяет то, что парсер уже считает хорошим | Каждая волна |
| **Протокол решения** | При ручном аудите записывать НЕ только pass/fail, но и причину (что именно неправильно: извлечение? классификация? датировка? CVE-маппинг?). Через 5+ волн паттерны ошибок покажут системный дефект парсера, а не случайный шум | Каждая волна |

**Запись слепой пере-аудит:**
```
# wave_5_blind_reaudit.md
Источник: Talos Intelligence (волна 6, принят на G0-8=97%)
Дата пере-аудита: 2026-XX-XX
Не смотрел первый результат до завершения.

| # | Запись | Первый вердикт | Слепой вердикт | Причина расхождения |
|---|---|---|---|---|
| 1 | ... | ✅ | ✅ | — |
| 2 | ... | ✅ | ❌ (CVE-маппинг неверен) | Парсер взял только title-CVE, в body был другой |
...

Итог: X/50 расхождений. Если >5 → источник 6 пересматривается.
```

### 0.10 Процедура отказа: третий статус (не только pass/fail)

**Проблема:** план говорит «не прошли ворота — не идём дальше», но не описывает,
что происходит с ИСТОЧНИКОМ, который провалился на волне 20 после того,
как 19 источников уже принято. Без явного правила это решается на ходу.

**Три статуса источника:**

| Статус | Условия | Действие |
|---|---|---|
| **ACCEPTED** | Все G0-1..G0-12 (+ GD при наличии) пройдены | Полная интеграция, auto-ingest |
| **PROVISIONAL** | G0-1..G0-7 (автоматические) пройдены, G0-8/G0-9 (ручные) в диапазоне 85-94% (ниже порога 95%, но не катастрофа) | Данные попадают в датасет с меткой `quality=provisional`; при обучении — sample_weight=0.5. На следующей волне пересмотреть |
| **REJECTED** | Любое G0 <85% ИЛИ G0-3/G0-4/G0-11 (structural) = fail | НЕ попадает в датасет. Записать причину, отложить. После модели 1 можно вернуться с улучшенным парсером |
| **DOWNGRADED** | Источник формально уровня A/B, но фактическое качество данных = C (например, старый RSS-фид без full-text) | Метка source_tier понижается; sample_weight=0.7; G0-8 пересчитывается с учётом нового тира |

**Правила перехода:**
1. PROVISIONAL → ACCEPTED: ручной аудит ≥95% на следующей волне
2. PROVISIONAL → REJECTED: два подряд PROVISIONAL без улучшения
3. REJECTED → повторная попытка: только после улучшения парсера ИЛИ изменения данных
4. DOWNGRADED — навсегда (структурное ограничение источника, не парсера)

**Запись статуса:**
```yaml
# data/source_status.yaml
mitre_attack:
  status: ACCEPTED
  wave: 1
  gate_results: {G0-1: pass, G0-2: pass, ..., G0-8: 97%, G0-9: 3% noise}
  provisional_count: 0
talos_blog:
  status: PROVISIONAL
  wave: 6
  gate_results: {G0-8: 91%}  # ниже 95%
  reason: "3/50 записей имели неверный CVE-маппинг: парсер брал CVE из related, не из primary"
  next_action: "исправить CVE-экстракцию, пере-аудит на волне 7"
old_rss_feed:
  status: REJECTED
  wave: 9
  gate_results: {G0-1: fail, G0-8: 72%}
  reason: "RSS отдаёт только 200 символов summary, body пустой; half items дубликаты"
  next_action: "отложено до появления API или full-text"
```

### 0.11 Бюджет времени: явный подсчёт (не по плану — по факту)

**Правило:** после первых 3 волн фиксировать фактическое время каждой волны
и экстраполировать на оставшиеся. Если суммарно >300 часов — проговорить
вслух, осознанно решить: продолжать / сократить список / изменить ворота.

| Волна | Источников | Оценка до старта | Факт (заполнять) | Дельта |
|---|---|---|---|---|
| 1 | MITRE ATT&CK + CWE + CAPEC | ~2ч | ___ | — |
| 2 | NVD API | ~1.5ч | ___ | — |
| 3 | CISA KEV + Advisories | ~1ч | ___ | — |
| 4 | GHSA + OSV + PyPA | ~2ч | ___ | — |
| 5 | PZ + PortSwigger + ZDI | ~2ч | ___ | — |
| — | — | — | — | — |
| **Итого (1-3)** | — | ~4.5ч | ___ (после волны 3) | — |
| **Экстраполяция (1-13)** | — | — | ___ × (13/3) | — |
| **Осознанное решение** | — | — | продолжаем / сокращаем / меняем | — |

**Если экстраполяция >300ч:**
- Сократить источников уровня C до топ-3 (H1 resolved, Synack, lobsters)
- Сократить источников уровня D до топ-3 (Exploit-DB, MSF, GHSA-linked)
- Автоматизировать G0-8 через LLM-разметку (вторая модель как auditor, затем человек-верификация 10 записей)
- Осознанно сузить scope до уровней A+B+E (50 источников вместо 77)

### 0.12 Разделение: автоматизированное vs ручное

| Ворота | Автоматизируемо | Метод | Ресурс |
|---|---|---|---|
| G0-1: Полнота | ✅ 100% | SQL COUNT WHERE IS NULL | Скрипт |
| G0-2: Разметка ≥95% | ✅ 100% | SQL COUNT | Скрипт |
| G0-3: Сбалансированность | ✅ 100% | SQL GROUP BY + HAVING | Скрипт |
| G0-4: Дедупликация | ✅ 100% | SQL + embedding cosine | Скрипт |
| G0-5: Temporal split | ✅ 100% | SQL MAX/MIN | Скрипт |
| G0-6: CVE-валидность | ✅ 100% | Cross-ref NVD/cvelist | Скрипт |
| G0-7: EPSS-валидность | ✅ 100% | MIN/MAX + consistency | Скрипт |
| G0-8: Ручной аудит | ❌ 0% | 50 записей глазами | ЧЕЛОВЕК |
| G0-9: Шум-оценка | ⚠️ 50% | Regex-label vs manual на 200 записях; сама выборка — автоматически, сверка — человек | ЧЕЛОВЕК |
| G0-10: Provenance | ✅ 100% | SQL COUNT | Скрипт |
| G0-11: Cross-consistency | ✅ 100% | SQL WHERE | Скрипт |
| G0-12: Coverage ≥3 source | ✅ 100% | SQL class×source matrix | Скрипт |
| GD-1: PoC-валидность | ✅ 100% | GHSA/NVD linked check | Скрипт |
| GD-2: Не-троян | ⚠️ 80% | Entropy+strings+URL heuristic; краевые случаи — человек | СКРИПТ+ЧЕЛОВЕК |
| GD-3: Metamorphic | ✅ 100% | Git metadata analysis | Скрипт |
| GD-4: Ratio ≤15% | ✅ 100% | COUNT ratio | Скрипт |

**Итого по ресурсам:**

| Ресурс | Ворота | Время на волну |
|---|---|---|
| **Скрипт (автоматически)** | G0-1..7, G0-10..12, GD-1, GD-3, GD-4 = 12 ворот | ~5 минут (SQL) |
| **Человек (вручную)** | G0-8 (50 записей), G0-9 (выборка+сверка) = 2 ворота | ~30-45 минут |
| **Скрипт+человек** | GD-2 (edge cases) = 1 ворота | ~10 минут |

**Узкое место = человек (G0-8 + G0-9): ~40-55 минут на источник × 77 источников = 51-71 час ТОЛЬКО ручного аудита.**

**Митигация (если 70+ часов неприемлемо):**
1. Первые 3 волны — полный ручной аудит (50 записей) — устанавливает базовую линию
2. Волны 4-13 — сокращённый ручной аудит (20 записей) + LLM-аудит 50 записей (слепой, та же процедура что П3-триаж)
3. LLM-аудит = fresh agent, не видит парсер/код, только сырые данные vs разметку
4. Расхождение LLM vs человек >10% → источник PROVISIONAL + полный ручной аудит
5. Слепая пере-аудит (0.9) остаётся ручной — это единственный контроль против дрейфа
6. G0-9 (шум-оценка): автоматизировать выборку, полуавтоматизировать сверку (LLM first-pass, человек confirm)

**Результат митигации: ~15-20 часов ручного вместо 70 + ~10 часов LLM-аудита = суммарно 25-30 часов контроля качества.**

### 0.13 Специфичные требования для каждой модели

**Модель 1 (MLP-классификатор):**
- Целевое количество: ≥150 000 размеченных items (сейчас 130K + экспертная разметка)
- Баланс классов: protocol_confusion — добрать до ≥150 примеров из ATT&CK/Project Zero
- Oversampling: SMOTE или class-weighted sampling для слабых классов
- Аугментация: для слабых классов — paraphrase + back-translation

**Модель 2 (EPSS→KEV предиктор):**
- Positives: ВСЕ 1 733 KEV + дата kev_date + EPSS-снапшоты на -1д, -7д, -14д ДО добавления
- Negatives: 50 000 случайных CVE с EPSS ≥0.1, НЕ в KEV на дату среза
- Дополнительные фичи: CVSS, CWE (embedded), product category, GitHub PoC star count
- Temporal validation: train <2026-06, val 2026-06..09, test ≥2026-10
-lead time distribution: для каждого KEV — сколько дней модель могла бы знать ЗАРАНЕЕ

**Модель 3 (Fusion):**
- Вход: выходы моделей 1+2 + граф-фичи (momentum, novelty, source_diversity, cluster_growth)
- Target: composite score, калиброванный на реальные KEV-исходы
- Требует: модели 1+2 стабильно работают в проде ≥48 часов

---

## Фаза 1: Модель 1 — MLP-классификатор (заменяет LogisticRegression)

### Архитектура

```
Input (384d embedding, L2-normalized)
  → Linear(384, 256) + ReLU + Dropout(0.3)
  → Linear(256, 128) + ReLU + Dropout(0.2)
  → Linear(128, 7)  # 7 классов таксономии
  → Softmax

Параметров: 384×256 + 256×128 + 128×7 = 98 304 + 32 768 + 896 + biases ≈ 132K
```

### Обучение на MacBook (M5, PyTorch + MPS)

```python
# Плейсхолдер — реальный код в scripts/train_mlp_classifier.py
model = MLPClassifier(input_dim=384, hidden=[256, 128], n_classes=7, dropout=0.3)
criterion = FocalLoss(alpha=class_weights, gamma=2.0)  # focal loss для дисбаланса
optimizer = AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)
scheduler = CosineAnnealingLR(optimizer, T_max=50)
# ~50 эпох на 130k примеров: <2 минуты на M5
```

### Итеративный цикл на Mac

```
┌─────────────────────────────────────────┐
│  v1 → train → eval на holdout           │
│    ├─ macro-F1 < baseline (0.649)?      │
│    │   → анализ: confusion matrix,      │
│    │     per-class P/R/F1               │
│    │   → гипотеза: добавить слой?       │
│    │     изменить lr? focal gamma?      │
│    │     oversampling ratio?            │
│    │   → v2 → train → eval              │
│    │   → ... (до сходжения)             │
│    └─ macro-F1 ≥ target?                │
│        → переходим к жёстким воротам    │
└─────────────────────────────────────────┘
```

### Ворота качества модели 1 (жёсткие)

| Ворота | Критерий | Сравнение |
|---|---|---|
| G1-1: macro-F1 | **≥ 0.75** на holdout (val ≥ 2026-07-01) | vs LR baseline 0.649 |
| G1-2: Worst-class F1 | **≥ 0.40** для КАЖДОГО класса | vs protocol_confusion 0.16 |
| G1-3: Accuracy | **≥ 0.95** на confident-подмножестве (conf ≥ 0.85) | vs LR 0.91 |
| G1-4: Calibration | ECE ≤ 0.05 (expected calibration error) | Надёжность вероятностей |
| G1-5: Inference speed | ≤ 1 мс на item (batch=1, CPU) | ONNX quantized |
| G1-6: Overfitting check | train-F1 - val-F1 ≤ 0.05 | Разрыв генерализации |
| G1-7: Stress test | 10 000 случайных шумовых векторов → 0% confident-классификаций | Устойчивость к мусору |
| G1-8: Абляция | Удаление любого hidden-слоя → macro-F1 падает ≥0.03 | Каждый слой полезен |

### Деплой на Debian

1. Экспорт в ONNX (quantized INT8): ~130K параметров → ~500KB файл
2. Копия в `/opt/zophiel/models/mlp_classifier_v1.onnx`
3. Инференс через onnxruntime (уже установлен)
4. Интеграция: `zophiel/classify.py` → заменяет LR-вызов на ONNX-вызов
5. maintain.py прогоняет → все items классифицируются новой моделью

### Отладка в прод

```
Деплой → 24ч наблюдение → сбор метрик:
  - per-class F1 на НОВЫХ items (не из train/val)
  - distribution shift (embedding drift)
  - confidence distribution
  - время инференса
  - memory footprint
→ Логи в /var/log/zophiel_ml_debug.log
```

| Прод-ворота | Критерий |
|---|---|
| P1-1: Стабильность | macro-F1 на новых items ≥ 0.90 × holdout-F1 |
| P1-2: Нет крашей | 0 SegFault / OOM за 24ч |
| P1-3: Latency | p99 инференса ≤ 5 мс |
| P1-4: Calibration в прод | ECE на новых items ≤ 0.08 |

**Не прошли прод-вороты → собираем логи → на Mac → чиним → повторный деплой.**

---

## Фаза 2: Модель 2 — EPSS→KEV предиктор

### Архитектура

```
Ветка A (temporal): 
  EPSS series (14 days × 4 features) → GRU(64) → dense(32)

Ветка B (static):
  [CVSS_score, CWE_id_emb, product_type_emb, days_since_disclosure,
   TF_ioc_count, github_poc_count] → Linear(64) + ReLU

Fusion: concat(32 + 64) → Linear(96, 32) + ReLU → Linear(32, 1) + Sigmoid

Параметров: ~50K (GRU) + ~20K (static) + ~5K (fusion) ≈ 75K
```

### Особенности обучения

- **Positives:** 1 733 KEV-CVE. Для каждого: EPSS на день ДО kev_date (сдвиг -14д)
- **Negatives:** 50 000 случайных CVE с EPSS < 0.5, НЕ в KEV (на дату среза)
- **Focal loss** (α=0.75 для positive, γ=2.0)
- **Temporal cross-validation:** train на KEV < 2026-06, val на 2026-06..09, test на ≥2026-10
- **Interpretability:** SHAP-значения для топ-фичей каждого предсказания

### Ворота качества модели 2 — временная целостность + метрики

#### G-temporal: против утечки времени (специфично для модели 2)

**Главный риск — утечка через временную корреляцию.** GRU над EPSS-траекториями —
ровно тот класс модели, где легче всего повторить циркулярность lex-velocity,
только незаметно. Урок уже оплачен: циркулярная валидация была поймана на
lex-velocity (05.10.2026), здесь ловить некому.

| Ворота | Критерий | Что проверяет |
|---|---|---|
| **GT-1: Temporal split** | train/val/test разделены по дате **первого наблюдения EPSS** для каждого CVE; НЕ случайный сплит | Нет утечки через рыночные события одного периода |
| **GT-2: Не-снапшот** | Данные — это ежедневный ряд EPSS-дельт, а не текущее значение повторённое назад | Модель учится на траектории, не на константе |
| **GT-3: Глубина истории** | ≥30 дней накопленных EPSS-рядов до начала обучения | 14-дневное окно GRU требует ≥30 дней |
| **GT-4: Correlation leakage** | Исключить CVE того же вендора из val → AUC не падает >0.03 | Модель не выучила «этот вендор всегда горячий» |
| **GT-5: Future info** | Для каждого KEV-positive в train: последний EPSS-снапшот строго ДО kev_date | Нет информации из будущего |

**Проверка GT-3 (критическая, на сегодня):**
EPSS-ряды начали копиться 2026-09-30. Сейчас 2026-10-03 — **3 дня истории**.
GRU на 14-дневном окне требует минимум 30 дней. Данных физически нет.

| Путь | Что | Когда |
|---|---|---|
| **A: Ждать накопления** | 30 дней = 30.10.2026; 60 дней = 30.11.2026 | Реалистично к концу ноября |
| **B: Статическая модель 2a** | Без GRU: [EPSS_current, CVSS, CWE_emb, TF_count, days_since_disclosure] → MLP на статических фичах | Прямо сейчас |
| **C: Реконструкция истории** | Проверить отдельно: публикует ли FIRST.org архивные EPSS-батчи по датам? Если да — скачать. Если нет — путь B единственный до накопления | Нужно проверить |

**Рекомендация:** модель 2a (статическая) сейчас → модель 2b (GRU) после 30.10.2026.

#### Метрические ворота

| Ворота | Критерий | Обоснование |
|---|---|---|
| G2-1: AUC-ROC | **≥ 0.85** на temporal test set | Ниже 0.8 — бесполезно |
| G2-2: Precision@100 | **≥ 0.30** (топ-100 → ≥30% реально в KEV в 14д) | Практическая ценность |
| G2-3: Recall@kev | **≥ 0.15** (≥15% будущих KEV при 5% FPR) | Раннее обнаружение |
| G2-4: Lead time | Медианная разница предсказание → KEV ≥ 7 дней | Опережение |
| G2-5: Calibration | Brier score ≤ 0.15 | Вероятности осмысленны |
| G2-6: Feature importance | Ни одна фича не доминирует (>60%) | Не выродилась в один сигнал |
| G2-7: Ablation | Удаление temporal ветки (для 2b) → AUC падает ≥0.05 | Временные паттерны полезны |
| G2-8: **Temporal integrity** | GT-1..GT-5 все пройдены | Без этого метрики бессмысленны |

### Деплой + интеграция

- ONNX → `/opt/zophiel/models/epss_kev_predictor.onnx`
- Вызов в `hot_cycle.py`: каждый новый EPSS-снапшот → скоринг всех CVE → top-N с score > 0.7 → алерт «ПРЕДСКАЗАНИЕ: вероятно KEV в 14д»
- Lifecycle: стадия 4.5 (PRE-EXPLOITED) — между PUBLIC и EXPLOITED

---

## Фаза 3: Модель 3 — Fusion-роутер

### Архитектура

```
Ветка 1: mlp_classifier → 7-dim probability vector
Ветка 2: epss_kev_predictor → 1-dim probability
Ветка 3: graph_features → [momentum, novelty, cluster_size, source_diversity]

Input: concat(7 + 1 + 4) = 12 фичей
  → Linear(12, 32) + ReLU
  → Linear(32, 16) + ReLU  
  → Linear(16, 1) + Sigmoid → unified_threat_score

Параметров: ~1K (крошечная — но это ОРКЕСТР)
```

### Ворота качества модели 3

| Ворота | Критерий |
|---|---|
| G3-1: Корреляция с KEV | Threat score коррелирует (Spearman ≥0.5) с реальным KEV-статусом |
| G3-2: Ранжирование | Top-100 threat scores → ≥40% в KEV или EPSS≥0.9 |
| G3-3: Улучшение против baseline | Fusion-алерт точнее (precision) чем каждый сигнал отдельно |
| G3-4: Latency | Полный pipeline (3 модели) ≤ 10 мс на CVE |

---

## Общая методология итераций

```
┌─────────────────────────────────────────────────────────────┐
│  ДАННЫЕ → МОДЕЛЬ N → ТЕСТ НА MAC → ЖЁСТКИЕ ВОРОТА           │
│    ├─ Не прошли → анализ → правка данных/архитектуры → ⤴    │
│    └─ Прошли → ДЕПЛОЙ НА DEBIAN → ПРОД-НАБЛЮДЕНИЕ 24Ч       │
│         ├─ Не прошли прод-вороты → ЛОГИ → НА MAC → ⤴        │
│         └─ Прошли → СЛЕДУЮЩАЯ МОДЕЛЬ                         │
│                                                              │
│  После модели 3: ПОЛНАЯ ИНТЕГРАЦИЯ                           │
│    → Все 3 модели работают вместе                            │
│    → Сквозной тест на fresh data (24ч live)                   │
│    → Сверка с ручной оценкой аналитика                       │
│    → Если расхождение → правим модели → повторный деплой     │
└─────────────────────────────────────────────────────────────┘
```

### Правила (железные)

1. **Одна модель за раз** — не начинаем модель N+1 пока модель N не в проде и стабильна
2. **Ворота не ослабляются** — если не прошли G1-2 (worst-class F1 ≥0.40), не идём дальше
3. **Каждая итерация версионируется** — `models/mlp_v1.onnx`, `mlp_v2.onnx`, ... + registry.json
4. **Rollback plan** — каждая модель имеет fallback (LR classifier для модели 1, threshold для модели 2)
5. **Логи всего** — train logs, eval metrics, prod inference stats, debug errors — всё в `/var/log/zophiel_ml_*.log`
6. **A/B тест** — при деплое новой модели: 20% трафика через старую, 80% через новую, сравнение через 24ч

---

## Реестр моделей (registry.json формат)

```json
{
  "mlp_classifier": {
    "version": 3,
    "champion": "mlp_v3.onnx",
    "metrics": {"macro_f1": 0.78, "worst_class_f1": 0.45, "ece": 0.03},
    "deployed_at": "2026-10-XX",
    "fallback": "weak_cls_v5.joblib",
    "history": [
      {"v": 1, "macro_f1": 0.70, "verdict": "rejected: G1-2 failed"},
      {"v": 2, "macro_f1": 0.75, "verdict": "rejected: G1-4 calibration ECE=0.08"},
      {"v": 3, "macro_f1": 0.78, "verdict": "accepted: all gates passed"}
    ]
  }
}
```

---

## Тайм-лайн (реалистичный)

| Этап | Ожидаемое время | Зависимость |
|---|---|---|
| 0: Сбор + верификация данных | 2-4 часа | Ничего |
| 1: MLP — итерации на Mac | 1-2 часа (3-5 версий) | Фаза 0 |
| 1: MLP — деплой + дебаг | 2-3 часа | Модель прошла ворота |
| 2: EPSS→KEV — итерации | 2-3 часа | Модель 1 в проде |
| 2: EPSS→KEV — деплой + дебаг | 2-3 часа | Модель 2 прошла ворота |
| 3: Fusion — итерации + деплой | 1-2 часа | Модели 1+2 в проде |
| Полная интеграция + тест | 2-3 часа | Все модели в проде |
| **Итого** | **12-20 часов** | Последовательно |

---

## Что НЕ делаем (осознанные ограничения)

1. **Не заменяем энкодер** (bge-small-ft) — доказано, что эмбеддинги не детектируют концепт-новизну; это предел метода, не архитектуры
2. **Не обучаем LLM** — микро-сети решают конкретные задачи классификации/предикции
3. **Не начинаем пока feedback=0** — пользовательская разметка — самый ценный сигнал; начните `python scripts/feedback.py alerts`
4. **Не гонимся за 100% метриками** — 0.75-0.80 macro-F1 реалистично; 0.95+ требует LLM-разметки

---

*План записан. Следующий шаг — подтвердить и начать Фазу 0 (сбор данных).*

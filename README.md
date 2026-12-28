# Zophiel — личная пассивная система раннего обнаружения угроз

## Сводка публикаций об угрозах

Одно сообщение об уязвимости часто появляется сразу в нескольких лентах. Я собрал на Python сервис, который читает открытые источники, объединяет повторы и сохраняет в SQLite связь публикации с её источниками. Утренняя сводка показывает новые оповещения и ошибки сбора. Для отправки уведомлений предусмотрена интеграция с Telegram.

[Тест объединения публикаций из двух источников](https://github.com/hikikomori2558/zophiel/blob/207211ffc5b31bb4092237872a947fd67d91767c/tests/test_dedup.py#L41) · [Формирование утренней сводки](https://github.com/hikikomori2558/zophiel/blob/207211ffc5b31bb4092237872a947fd67d91767c/scripts/morning_digest.py#L50)

> **EN TL;DR.** A personal, zero-budget, passive threat-intelligence system: ~90 public
> sources (RSS, arXiv, HN, SecLists, NVD, GHSA, EPSS, KEV, ThreatFox, Reddit, Twitter/X via
> nitter) are continuously collected into a 228K-item corpus; micro-MLPs classify threats
> (macro-F1 0.85 on the NVD domain), a cohort-designed KEV-entry predictor ranks 718K CVEs
> with R@1000 = 1.0, and every measurement is preregistered into an append-only hash chain.
> Built solo in ~6 weeks with LLM-assisted development; the full decision log and honest
> validation (including the failures) are in `docs/`.

---

## Зачем я это построил

Мне нужен был личный инструмент постоянного контроля надвигающихся и уже идущих угроз:
не разовый скан, а конвейер, который каждые два часа собирает публичные источники,
замечает новое раньше агрегаторов и приносит это в Telegram. Двух ограничений я
придерживался с первого дня: **нулевой бюджет** (только железо, что уже было, и
электричество) и **пассивный сбор** — собственного сканируемого диапазона у меня нет,
поэтому никакого активного зондирования, только OSINT.

Система названа в честь Зофиэля — ангела мудрости. Скромно, но честно описывает
ожидания: не автоматический аналитик, а радар с прилагающейся методологией.

## Что получилось

| Компонент | Результат |
|---|---|
| Корпус | 228K items, 90 источников, история до 2007 года |
| Модель 1 (классификация) | MLP 6.5M параметров, macro-F1 **0.852** на NVD-домене; на реальном фид-домене честно **0.41–0.61** (см. «Честная валидация») |
| Модель 2 (прогноз KEV) | GRU-ранжирование: **все 34 будущих KEV в топ-1000 из 718K** (R@1000 = 1.0), медианный lead-time 22–28 дней у пойманных |
| EPSS-хранилище | 120 млн строк / 365 дней |
| Доставка | Telegram-бот, оперативные досье-пакеты (REPORT.md + данные + nuclei-шаблоны) |
| Методология | append-only hash-chain с независимым верификатором, предрегистрация метрик, blind-триаж |
| Тесты collector | 316 passed |

Система работает на трёх машинах (прод на debian 24/7, Mac для обучения на MPS,
независимый верификатор на VSP), связанных Tailscale.

## Архитектура

```
Источники (90): RSS/Atom, arXiv, HN, SecLists, GHSA, Reddit×8, Twitter/nitter,
                NVD, EPSS (FIRST), KEV, ThreatFox
        │
        ▼
  ┌───────────────┐   ladder: direct → proxy(xray) → camoufox → captcha
  │ collector     │──(TLS-fingerprint / JS-рендер / WAF / капча — по лестнице)
  │ (оркестратор) │
  └──────┬────────┘
         ▼
  SQLite: items (дедуп 2 уровня + семантический)
         │
         ▼
  ┌─────────────────────────────────────────────────┐
  │ Обработка: эмбеддинги (bge-small-ft) → новизна  │
  │ → кластеры → ML-классификация (MLP v9, 4 кл.)   │
  │ → LLM-триаж (вслепую, с quorum-логом)           │
  └──────┬──────────────────────────────────────────┘
         ▼
  cve_facts: 384K CVE, EPSS-траектории, KEV, ThreatFox
         │
         ▼
  ┌──────────────────────────────┐    ┌──────────────────────────┐
  │ Модель 2: прогноз входа в KEV│    │ trend/novelty/hot_watch  │
  │ (когортный дизайн, hGB+GRU)  │    │ → досье-пакеты → TG      │
  └──────────────────────────────┘    └──────────────────────────┘
         │
         ▼
  hash-chain (append-only) ← независимый верификатор на отдельной машине
```

## Честная валидация — главный результат проекта

На 85% NVD-корпуса модель показывает macro-F1 0.852. Ручная разметка 200 реальных
фид-айтемов дала **0.408**: почти 40% потока — контент вне таксономии, и «0.85»
описывала NVD, а не систему. Я это зафиксировал как главный урок проекта, а не спрятал:

- добавил класс **UNK** (модель учится говорить «вне таксономии», а не лгать INF/TB/TR) —
  v9.1: non-CVE macro-F1 0.592, UNK precision 0.93;
- ввёл статусы метрик **EVIDENCE / AGREEMENT / OPERATIONAL**: в деплой-гейтах
  разрешены только объективные эталоны (CWE-класс, вход в KEV), самопроверки
  LLM — только как AGREEMENT;
- дважды поймал и отозвал **утечку будущего** (модель 2 v1 с «AUC 0.957» была
  выброшена и переписана на когортный дизайн; словарь lex-velocity ссылался сам
  на себя — рекомендация отозвана).

Вся хронология ошибок и исправлений — `docs/ML_LESSONS_LEARNED.md` (24 ошибки)
и `docs/VALIDATION_FINDINGS_2026-10-08.md`.

## Методология, в которую я верю

1. **Потолок точности задаётся данными.** Свип 70× по размеру (92K → 6.5M
   параметров, 200 эпох × 246K примеров) не сдвинул F1 выше плато 0.878.
   Дальше двигают данные: полные дампы, GHSA-добор, rule-LF, а не архитектура.
2. **Предрегистрация.** Гипотеза, сплит, метрика и порог пишутся в hash-chain
   до замера; изменить порог можно только новой записью с причиной и датой.
3. **Темпоральная чистота.** Признаки строго ≤ T; плацебо-тесты
   (перемешанные метки) в каждом релизе.
4. **Абстенция важнее смелости.** `NONCVE_AUTO_ALLOWED=False`: модель на
   не-CVE контенте не автоматируется.
5. **Атомарность записей.** registry.json обрезался дважды — теперь все
   реестры пишутся tmp+fsync+rename.

Полный список из 10 правил (R1–R10) и контрольных точек —
`docs/PLANS_A_B.md`, застывшие запреты — `docs/LOCKED_DECISIONS.md`.

## Структура репозитория

```
├── zophiel/          Python-пакет: collector, db, classify, novelty, graph,
│                     telemetry, incident, notify, secman (секреты через env)
├── scripts/          85 скриптов конвейера: сбор, обучение, скоринг, досье,
│                     witness-цепочка, кроны
├── config/           sources.yaml (90 источников), settings.yaml, env.example
├── models/           registry.json — реестр принятых моделей (веса не в git:
│                     обучаются скриптами из scripts/)
├── tests/            юнит-тесты
├── docs/             вся документация проекта (индекс ниже)
└── collector/        оркестратор сбора: лестница мутаций, пул camoufox,
                      captcha-роутер, egress-guard; 316 тестов
```

Быстрые ссылки по коду: конвейер сбора — `zophiel/collector/`, classifier с
registry-драйвером — `zophiel/classify.py`, прогноз KEV —
`scripts/epss_kev_v2_train.py` + `scripts/epss_kev_score_v3.py`, лестница
мутаций — `collector/src/scraper_orchestration/mutation/manager.py`,
witness-цепочка — `scripts/llm_triage.py`.

## Быстрый старт

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp config/env.example .env          # заполнить ключи (LLM API; TG — опционально)
.venv/bin/python -m pytest tests/ -q
.venv/bin/python scripts/maintain.py   # полный конвейер одним прогоном
```

База данных и дампы NVD/EPSS в git не входят (`data/` в .gitignore) —
они собираются конвейером с нуля; рецепт холодного старта —
`docs/bootstrap_runbook.md`.

## Индекс документации

| Документ | О чём |
|---|---|
| [docs/DECISIONS.md](docs/DECISIONS.md) | **Лог всех ключевых решений от первого лица** — почему так, а не иначе |
| [docs/ZOPHIEL_PRODUCTION_MANUAL.md](docs/ZOPHIEL_PRODUCTION_MANUAL.md) | Производственный мануал: весь конвейер, рецепты, деревья решений |
| [docs/PROJECT_REPORT_2026-10-08.md](docs/PROJECT_REPORT_2026-10-08.md) | Отчёт от первой идеи до текущего состояния |
| [docs/CHRONOLOGY_2026-09-30_10-08.md](docs/CHRONOLOGY_2026-09-30_10-08.md) | Поминутная хронология разработки с метками источников |
| [docs/ML_LESSONS_LEARNED.md](docs/ML_LESSONS_LEARNED.md) | 24 ошибки в формате «что → почему → как → как проверить» |
| [docs/VALIDATION_FINDINGS_2026-10-08.md](docs/VALIDATION_FINDINGS_2026-10-08.md) | Честные результаты валидации, включая провалы |
| [docs/PLANS_A_B.md](docs/PLANS_A_B.md) | Методология: R1–R10, контрольные точки CP-A/CP-B, предрегистрация |
| [docs/LOCKED_DECISIONS.md](docs/LOCKED_DECISIONS.md) | Застывшие запреты Z1–Z6 и разрешения R-A..R-E (анти-регрессия) |
| [docs/SYSTEM_PIPELINE.md](docs/SYSTEM_PIPELINE.md) | Описание потока данных от источников до доставки |
| [docs/LABELING_PROTOCOL.md](docs/LABELING_PROTOCOL.md) | Протокол разметки: мультипроход, кворум, дрейф-тест |
| [docs/metrics_registry.md](docs/metrics_registry.md) | Реестр метрик со статусами EVIDENCE/AGREEMENT/OPERATIONAL |
| [docs/security_notes.md](docs/security_notes.md) | Заметки по безопасности собственной инфраструктуры |
| [docs/bootstrap_runbook.md](docs/bootstrap_runbook.md) | Холодный старт с нуля |
| [docs/success_cases/](docs/success_cases/) | Разобранные случаи успешного срабатывания |

## Стек

Python 3.12, PyTorch (MPS/CPU), TorchScript + INT8 dynamic quantization,
scikit-learn (HistGradientBoosting), Sentence-Transformers (bge-small-en-v1.5
с контрастивным файнтюном), FastAPI (fetch-сервис camoufox), Playwright/Camoufox
(anti-detect), Docker (3 контейнера), systemd (4 сервиса), Tailscale, SQLite
(WAL), Telegram Bot API. Оркестратор collector — отдельный пакет с собственным
набором тестов.

## Ограничения (читать до использования)

- Это **личный** инструмент: таксономия, пороги и источники заточены под мои
  сценарии, SLA нет.
- «0.85» — это NVD-домен; на реальном потоке качество ниже и измеряется
  отдельными контрольными точками (см. валидацию).
- Оценка ценности (точность алертов против моего собственного чтения лент)
  — открытая контрольная точка CP-A8.
- Активные парсеры (Reddit/Twitter) — осознанный low-volume сбор публичных
  страниц без авторизации: частоты ограничены, приоритет официальным
  API и фидам.

## Лицензия

MIT — см. [LICENSE](LICENSE).

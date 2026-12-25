# Кластерный lex-сигнал (N7: повторяющиеся OOV-термины кластера)

Сигнал из docs/synthetic_injection.md Часть 3: документный novelty_lex новые концепты не отделяет (35% @ FP 17%), но повторные OOV-термины набора документов — отпечаток нового класса. Здесь: классы синтетики = псевдокластеры, затем та же метрика на кластерах реального графа. Прогон 2026-09-30T21:01Z. В базу скрипт не пишет.

Словарь корпуса: 8284 docs / 49662 unigram (90д окно с 2026-07-02T21:01:27Z, zophiel/lexnov.build_vocab — тот же, что у items.novelty_lex).

## Валидация на синтетике (12 док/класс, seed 7, как в Части 3)

| Псевдокластер | n docs | cluster_lex | топ повторных OOV-терминов |
|---|---|---|---|
| quorum-poisoning | 12 | 8 | affinity(8), heartbeats(6), east-west(6), service-mesh(3), bent(3), gossip-epoch(3) |
| glyph-confusion | 12 | 13 | homoglyph(9), joiners(6), confusable(6), canonical-encoding(3), autonomous-coding(3), code-point(3) |
| lease-squatting | 12 | 11 | lease-squatting(6), wedges(3), starve(3), storms(3), renewal-cost(3), intends(3) |
| orbital-ephemeris | 12 | 22 | corridor(6), catalogues(6), baiting(6), ephemeris-poisoning(3), miscoordination(3), debris(3) |
| synthesis-watermark | 12 | 8 | three-pass(3), transplantation(3), recoded(3), synonymous(3), folding-tolerance(3), function-preserving(3) |
| benign (один набор) | 12 | 0 | — |

**Detection: 5/5 классов (cluster_lex >= 1). FP: 0/1 benign-набор.**
Уровень синтетики (минимум по классам): cluster_lex >= **8** (per-item >= 0.667).

## Реальный граф: прогон 2026-09-30T15:55:00

133234 items / 86 кластеров (built 2026-09-30T15:55:00Z). «Живой» кластер = >= 5 items за 90д окно: **74 из 86**. Выбор графа — последний по built_at (как alert_quality.py); emerging_topics.py сейчас выбирает по n_items DESC (=2026-09-30T13:35:43 — расхождение стоит унифицировать владельцу)

cluster_lex живых кластеров: p50=152, p90=620, max=3635; freshborn: p50=172, p90=698.

**Селективность на уровне синтетики (8):**

| вариант метрики | живых кластеров выше уровня | доля |
|---|---|---|
| cluster_lex (сырой) | 72/74 | 97.3% |
| cluster_lex per-item (>= 0.667) | 0/74 | 0.0% |
| cluster_lex_fresh (рождённые <14д) | 73/74 | 98.6% |
| cluster_lex_excl (fresh + сконцентрирован в кластере) | 73/74 | 98.6% |

### Топ-10 живых кластеров по cluster_lex

| кластер | items | за 90д | cluster_lex | per-item | freshborn | fresh/док | топ повторных OOV-терминов (df) | свежие заголовки |
|---|---|---|---|---|---|---|---|---|
| c1 | 6361 | 997 | 3635 | 0.571 | 4350 | 4.4 | mcp-compatible(26), repl(24), pinecone(21), re-explain(21), emotion(19), essays(15), dbs(15), heartbeat(14) | Our AI-driven tabletop exercise accidentally went live ; I Want Better Reporting on AI Genie Behavior; Introducing Adversary Intelligence: LLM Tradecraft |
| c3 | 4986 | 168 | 2390 | 0.479 | 2753 | 16.4 | interviewing(56), politics(30), angel(29), hners(26), purchased(26), techcrunch(25), bachelor(25), entrepreneurship(25) | Show HN: An AI wedding concierge I built and ran at my ; Ask HN: Finding Communities as an Introvert; Ask HN: Do you have small victories to share for us to  |
| c2 | 5466 | 1435 | 1668 | 0.305 | 2194 | 1.5 | operationalized(10), groundwork(10), emotion(10), abac(9), memory-augmented(9), undesired(8), synergy(8), role-play(8) | Lights, Camera, Attack: Exploiting Temporal HDR Fusion ; Selective Channel Restoration for Backdoored Vision-Lan; Quoting Anthropic Frontier Red Team |
| c6 | 3865 | 374 | 1475 | 0.382 | 1691 | 4.5 | dwork(20), galois(18), wiretap(17), pseudo(16), chaos-based(16), kljn(15), bijective(14), characterizations(14) | Dagger: Decoupling-based Model Stealing Attack against ; A Function-level Dataset of Vulnerable and Fixed Source; China-nexus UAT-11587 targets government and policy org |
| c12 | 2590 | 73 | 827 | 0.319 | 994 | 13.6 | full-disclosure(32), secunia(30), full-disclosure-charter(30), lastpass(24), keepass(12), metasploit(12), cissp(11), yubikey(10) | Quoting @joedaroo; Show HN: NSL – WSL for Linux; Paint It Blue: Reversing Win32k's Callbacks |
| c5 | 4697 | 145 | 704 | 0.150 | 765 | 5.3 | ossa(76), drupal(64), cve-request(35), secunia(27), gnupg(24), mediawiki(21), libvirt(19), openjdk(15) | CPython [CVE-2026-12345] Race condition in tempfile.Tem; chore: generate CVEs metadata 🤖; Why "Extension Blocked" Doesn't Mean Safe: Rethinking F |
| c7 | 3660 | 52 | 698 | 0.191 | 740 | 14.2 | libtiff(48), secunia(48), openoffice(45), scsi(25), graphicsmagick(24), jasper(24), activex(23), infoleak(21) | Linux KVM/x86 (tested on 6.1.74): guest-triggered host ; [NotCVE-2026-0017] game-music-emu (libgme) 0.6.5 and Ea; [NotCVE-2026-0019] game-music-emu through 0.6.5 VGM Com |
| c17 | 2269 | 302 | 669 | 0.295 | 799 | 2.6 | wiretap(57), wsn(42), manets(34), manet(24), transmitters(16), aodv(15), pre-distribution(13), devised(11) | How are teams handling stateful detection degradation w; DecoyTrace: Toxic Decoys for Active Defense in Decentra; OPFL: Optimistic Verification of Federated Learning via |
| c49 | 997 | 9 | 505 | 0.507 | 550 | 61.1 | full-disclosure(36), secunia(35), full-disclosure-charter(35), nullcon(28), dc4420(27), bsides(27), hitb-announce(20), presenters(19) | Teams meeting audio and roster data remain accessible v; CFP No cON Name 2k26 - Palma, Mallorca - Spain; Pwnd Blaster: Hacking your PC using your speaker withou |
| c8 | 3355 | 240 | 502 | 0.150 | 599 | 2.5 | bitcoins(40), gox(19), zcash(17), kraken(16), tamper-proof(14), rackspace(11), dogecoin(11), ico(11) | There's a new way to break RSA that's faster than anyth; Making Duplicate Reimbursement Unrepresentable: A Verif; Bitget hacked via zero-day in third-party security prod |

### Диагностика freshborn (рождение словаря)

cluster_lex_freshborn = термины с df >= 2 в кластере, впервые появившиеся в корпусе окна за последние 14д (голова окна 2026-09-30); excl-вариант дополнительно требует, чтобы почти все вхождения термина в окне лежали в самом кластере. Всего новорождённых терминов корпуса: 7127 на 1777 документов = **базовый приток 4.0 fresh/док**.

| кластер | items | за 90д | freshborn | fresh/док | топ новорождённых терминов (df) |
|---|---|---|---|---|---|
| c1 | 6361 | 997 | 4350 | 4.4 | bookmark(27), drag-and-drop(27), mcp-compatible(26), repl(24), pinecone(21), re-explain(21), emotion(19), docx(19) |
| c3 | 4986 | 168 | 2753 | 16.4 | interviewing(56), freelancer(50), agile(36), politics(30), angel(29), salaries(28), hners(26), purchased(26) |
| c2 | 5466 | 1435 | 2194 | 1.5 | phrasing(13), prefilling(12), sensory(10), operationalized(10), groundwork(10), safety-aware(10), emotion(10), abac(9) |
| c6 | 3865 | 374 | 1691 | 4.5 | lattices(26), secondly(20), dwork(20), galois(18), non-commutative(17), wiretap(17), pseudo(16), chaos-based(16) |
| c12 | 2590 | 73 | 994 | 13.6 | apos(39), full-disclosure(32), secunia(30), full-disclosure-charter(30), lastpass(24), distros(19), savvy(14), keepass(12) |

## Почему синтетика 5/5 не переносится на реальный граф

1. **Кавиат самопокрытия.** build_vocab включает все канонические passed_prefilter items 90д окна — в том числе членов живых кластеров, поэтому сырой repeated OOV кластера приходит только из его items старше окна (19-летний бэкфилл: secunia, libtiff, full-disclosure-charter...). Кластеры в 100-500 раз крупнее 12-доковых синтетических классов — абсолютный счёт терминов несопоставим (p50 = 152 против уровня 8).
2. **Базовый приток.** Реальный корпус получает ~4.0 новых терминов/док (имена, продукты, casual-лексика HN-источников); синтетический benign-набор написан словарём корпуса и даёт 0/док — он занижает базу на порядки, поэтому «fresh»-варианты столь же неселективны (98.6%). Даже excl-ограничение не спасает: у больших кластеров достаточно собственных редких слов.
3. Что осталось бы честным кандидатом: сравнение fresh-СКОРОСТИ кластера с базой корпуса (z-score к 4.0/док), а не абсолютный счёт — но это уже новая калибровка, требующая holdout-гейта ТЗ 10.3 и утреннего решения владельца. Ночью боевые пороги не менялись.

## Гейт боевого применения (ТЗ 10.3)

- синтетика: detection 5/5 при benign FP 0/1 — ok;
- селективность на реальном графе: raw 97.3% (нужно < 5%) — НЕ пройдено (fresh 98.6%, excl 98.6%, per-item 0.0% вырожденно-строг);
- **Вердикт: гейт НЕ пройден — кандидат НЕ принят: селективность на реальном графе не достигнута: 97.3% живых кластеров выше уровня синтетики (нужно < 5%); fresh/excl-варианты столь же неселективны (98.6%/98.6%) — реальный базовый приток свежей лексики (4.0 fresh/док) на порядок выше синтетического benign-ноля.**

Подготовлено (выключено по умолчанию): флаг `--lex-boost` в scripts/emerging_topics.py — добавляет cluster_lex / lex_terms / freshborn в meta алерта и пометку `[LEX]` в заголовке при превышении уровня синтетики. Текущий уровень (>= 8) на реальном графе неселективен (см. выше) — включение флага без перекалибровки запрещено гейтом; сначала утренняя проверка владельцем и holdout.

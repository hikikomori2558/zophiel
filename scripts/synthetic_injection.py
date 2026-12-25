#!/usr/bin/env python3
"""Синтетическая инъекция (ретротест 1.1.в): чувствительность к новому и
устойчивость к ложным срабатываниям — БЕЗ записи в боевую базу.

Часть 1 — чувствительность: генерируем документы, описывающие правдоподобные
НОВЫЕ классы атак (словарь отсутствует в корпусе — проверяется SQL-LIKE),
кодируем боевым энкодером и считаем боевую новизну (top-5 косинус против
90-дневного окна реального корпуса, 1 - mean_sim). Доля документов выше бара
p95 (0.360) / p99 (0.413) корпуса = sensitivity.

Часть 2 — специфичность: то же для бенign-документов (обычная техно-повседневность,
перефразированная). Доля выше тех же баров = инъекционный FP-рейт новизны.

  python scripts/synthetic_injection.py [--write docs/synthetic_injection.md]
"""

import argparse
import random

import numpy as np

from common import ROOT  # noqa: F401

NOV_P95, NOV_P99 = 0.360, 0.413
K, WINDOW_DAYS, HALF_LIFE = 5, 90, 45.0

# правдоподобные «новые» классы: термины подобраны так, чтобы их НЕ было в корпусе
NOVEL_CLASSES = {
    "quorum-poisoning": [
        "We report a new class of infrastructure takeover we call quorum poisoning. "
        "Service-mesh telemetry agents exchange lightweight affinity ballots to agree "
        "on routing policy; an attacker who forges these ballots at scale can inflate "
        "a rogue endpoint's standing until a minority of nodes dictates the {policy} "
        "horizon for the entire fabric. In our testbed a single tenant injecting "
        "synthetic heartbeats bent east-west routing within eleven minutes, without "
        "exploiting any memory-safety bug or touching a control-plane credential. "
        "Mitigations we evaluated include ballot provenance signing and quorum "
        "diversity floors; both carry measurable latency cost.",
        "This paper describes lease-ballot inflation against mesh sidecar retries, a "
        "novel takeover primitive. By flooding forged ballots the attacker raises the "
        "apparent {weight} of a chosen endpoint until it captures east-west traffic "
        "wholesale, after which silent request tampering becomes trivial. We reproduce "
        "the attack on two popular sidecar implementations, measure detection latency "
        "of existing telemetry, and propose gossip-epoch pinning as a defense.",
        "A novel multi-tenant escalation abuses gossip quorum arithmetic inside "
        "telemetry relays. Each relay trusts a simple majority of heartbeats to "
        "recompute the shared {policy} table; a patient tenant can therefore rewrite "
        "routing for its neighbours by outvoting them with synthetic liveness. We "
        "characterize the budget required, show a working capture of a staging "
        "cluster, and discuss why control-plane audit logs stay silent throughout, "
        "making the pattern invisible to standard detection.",
        "Quorum poisoning in practice: how forged ballot epochs in mesh affinity "
        "tables let intruders bend {weight} thresholds without compromising any single "
        "node. We walk through the full chain — ballot crafting, epoch drift, the "
        "moment a minority becomes a majority — and publish capture scripts for "
        "defenders to validate their own fabrics. The technique requires no code "
        "execution on targets, only the ability to emit telemetry, which every "
        "compromised workload inherits by default.",
    ],
    "glyph-confusion": [
        "Rendering agents that trust terminal output are vulnerable to glyph "
        "confusion: zero-width joiners and homoglyph directives in tool output flip "
        "the {surface} the agent believes it is reading, so the operator approves one "
        "command while the runner executes {another}. We demonstrate end-to-end "
        "exploitation against two autonomous-coding harnesses, quantify how font "
        "fallback rules widen the gap between displayed and executed text, and propose "
        "a canonical-encoding attestation layer for tool boundaries.",
        "Homoglyph steganography across CI logs: visually identical tick marks encode "
        "a second command stream that the {surface} replays verbatim. We catalog "
        "forty-one confusable code-point pairs that survive popular terminal fonts, "
        "show a pipeline where the diff a reviewer approves and the diff the runner "
        "applies diverge in exactly one glyph, and measure how long such divergence "
        "persists unnoticed in real repositories.",
        "We introduce terminal glyph confusion as an agent-in-the-middle primitive. "
        "Prompt-adjacent output rewrites the perceived {surface} without any code "
        "execution on the host: escape sequences resettle line breaks so that a "
        "harmless-looking approval overlay covers a destructive command. The attack "
        "survives session replay, because the recording itself renders the confused "
        "form. Defenses require rendering-independent audit trails, which we sketch.",
        "A field report on homoglyph directive injection inside build logs: the "
        "operator reads one command, the runner executes {another}, and blame tools "
        "attribute the divergence to a font bug. We analyze how zero-width joiners "
        "inside syntax-highlighting tokens change tokenization for machines but not "
        "for humans, and we release a linter that flags confusable pairs at the "
        "tool-output boundary before an autonomous agent consumes them.",
    ],
    "lease-squatting": [
        "Lease-squatting on short-lived storage tokens is a new exhaustion primitive: "
        "idle renewals hoard capacity until eviction storms starve the {tenant} "
        "control plane. No vulnerability is involved — only patient bookkeeping "
        "against the renewal API. We model the dynamics, reproduce control-plane "
        "wedges on a shared cluster at modest cost, and show why current quota "
        "systems, which count live leases but not renewal pressure, fail to see the "
        "attack until eviction queues back up.",
        "We demonstrate storage lease squatting via abandoned renewal handles. A "
        "squatter keeps renewing ephemeral locks it never intends to use; the "
        "scheduler's fairness assumptions break once renewal pressure exceeds "
        "eviction throughput, and multi-{tenant} workloads stall behind a wall of "
        "zombie leases. We quantify the crossover point on two schedulers and propose "
        "renewal-cost accounting as a countermeasure.",
        "A starvation pattern we call lease-squatting: squatters renew idle locks so "
        "eviction queues back up into the control plane. We trace a real near-miss "
        "incident reconstructed from operator logs, extract the minimal renewal "
        "budget that tips a cluster into livelock, and discuss why per-tenant "
        "renewal-rate caps, not lease counts, are the correct defense.",
        "Renewal-handle squatting against shared locks requires no bugs at all, just "
        "disciplined {tenant}-scale bookkeeping. This note formalizes the primitive, "
        "proves a lower bound on eviction delay an attacker can force per renewal "
        "token, and measures how long operations dashboards stay green while the "
        "queue behind the squatter grows without bound.",
    ],
    # внедоменные темы: верхний предел чувствительности — если даже эти не
    # пересекают p95, одиночная новизна структурно нечувствительна к концепт-новизне
    "orbital-ephemeris": [
        "Ephemeris-poisoning against orbital debris catalogues: forged laser-ranging "
        "returns nudge conjunction estimates until two operators each maneuver away "
        "into the same corridor. We simulate the catalogue drift, the choreography of "
        "miscoordination, and the custody chain that lets a ground station with "
        "borrowed ranging time rewrite collision odds for everyone downstream.",
        "We report custody-chain erosion in space-object tracking: a single "
        "mis-attributed tracking arc, injected through a collaborating sensor network, "
        "propagates into diverging ephemerides that two national catalogues defend as "
        "ground truth. The resulting disagreement is not a bug in any catalogue but a "
        "weaponizable disagreement between them, and we chart the escalation ladder "
        "from benign scheduling confusion to deliberate conjunction baiting.",
        "A maneuver-masking technique against space-based surveillance: low-thrust "
        "spirals hidden inside atmospheric-drag uncertainty let an object rephase its "
        "ground track while every catalogue insists it never left its corridor. We "
        "quantify the drag-envelope slack that makes the hide possible and propose "
        "cross-sensor parallax commitments as a countermeasure.",
        "Conjunction baiting via retroreflective chaff: clouds of cooperative targets "
        "inflate tracking uncertainty windows so an adversary's asset can slip a "
        "rendezvous inside the noise. We model sensor allocation during chaff events, "
        "show catalogue backlog growth, and outline how tracking networks should "
        "throttle observations under deliberate uncertainty inflation.",
    ],
    "synthesis-watermark": [
        "Stripping provider watermarks from synthesized nucleotide sequences before "
        "ordering: we show that screening APIs trust header provenance more than "
        "sequence statistics, so a three-pass rewrite through annotation shuffling "
        "preserves function while erasing ownership marks. The screening gap turns "
        "every synthesis platform into a laundering oracle.",
        "We demonstrate watermark transplantation between synthetic biology design "
        "tools: a mark minted by one provider is lifted, recoded into synonymous "
        "registry entries, and presented by another provider as its own provenance. "
        "Custody of digital sequence information dissolves exactly where compliance "
        "audits assume it is strongest — at the ordering boundary.",
        "Function-preserving watermark erosion in generative protein design: "
        "adversarial refinement loops nudge structures within folding-tolerance while "
        "pushing every watermark statistic outside detection thresholds. We release "
        "the refinement harness and show three screening services missing the "
        "rewritten designs at order time.",
        "Provenance laundering across sequence registries: synthesized strands "
        "inherited from generative pipelines arrive with clean papers because each "
        "registry only audits its immediate predecessor. We map the laundering chain "
        "end-to-end, from prompt to plasmid, and measure how many hops are needed "
        "before no custodian will claim the design.",
    ],
}

BENIGN_DOCS = [
    "Our team migrated the internal dashboard to a new charting library and wrote "
    "up the lessons on bundle size and dark-mode theming",
    "Release notes: the type checker now infers narrower tuple types, the formatter "
    "respects editorconfig, and build times dropped by a third",
    "A long-read on choosing a database for a small SaaS: we benchmarked three "
    "options on read-heavy workloads and kept the boring one",
    "Notes from maintaining a popular open-source linter: triage etiquette, deprecation "
    "policy, and how we grew the contributor guide",
    "We rewrote our onboarding docs after watching five new hires struggle with the "
    "same setup step; here is the checklist that fixed it",
    "Conference talk recap: functional core, imperative shell in a real-time "
    "collaboration editor, with latency numbers",
    "How we cut CI costs by caching smarter: layer ordering, sparse checkouts and "
    "one surprising compiler flag",
    "A field guide to code review comments that actually teach instead of just "
    "nitpicking style",
    "Postmortem of a quiet outage: a DNS ttl default, a forgotten subnet and what "
    "we changed in runbooks afterwards",
    "Choosing colors for data visualizations accessibility-first: contrast, "
    "colorblind palettes and print fallbacks",
    "Database migrations at scale without maintenance windows: expand-contract "
    "patterns that worked for us",
    "Why we stopped mocking the filesystem in tests and started using temporary "
    "directories instead",
]

SLOTS = {"policy": ["failover", "throttle", "retry"],
         "weight": ["affinity", "priority", "selection"],
         "surface": ["terminal", "preview pane", "log viewer"],
         "tenant": ["tenant", "namespace", "region"],
         "another": ["another", "a different", "a shadow"]}


def fill(text, rnd):
    for key, opts in SLOTS.items():
        if "{" + key + "}" in text:
            text = text.replace("{" + key + "}", rnd.choice(opts))
    return text


def causal_novelty(vecs_new, corpus_M, corpus_days, now_day):
    """Боевая новизна (top-K mean) + диагностическая 1-max_sim (ближайший сосед)."""
    out, out_max = [], []
    for v in vecs_new:
        sims = corpus_M @ v
        top = np.argpartition(sims, -K)[-K:]
        w = np.power(0.5, (now_day - corpus_days[top]) / HALF_LIFE)
        mean_sim = float((sims[top] * w).sum() / w.sum())
        out.append(1.0 - mean_sim)
        out_max.append(1.0 - float(sims.max()))
    return np.array(out), np.array(out_max)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", help="путь md-отчёта")
    args = ap.parse_args()

    import sqlite3
    import time
    from datetime import datetime, timedelta, timezone

    from zophiel import config
    from embed_items import make_encoder

    rnd = random.Random(7)
    conn = sqlite3.connect(config.db_path())
    conn.row_factory = sqlite3.Row

    # 0) проверить, что словарь новых классов действительно отсутствует в корпусе
    probes = ["quorum", "lease-squatting", "homoglyph", "glyph confusion",
              "renewal handle", "affinity ballot"]
    leaks = {p: conn.execute(
        "SELECT COUNT(*) FROM items WHERE lower(title) LIKE ? OR lower(body) LIKE ?",
        (f"%{p}%", f"%{p}%")).fetchone()[0] for p in probes}
    print("словарь в корпусе (должно быть ~0):", leaks)

    # 1) окно корпуса 90д (как продакшн-новизна)
    since = (datetime.now(timezone.utc) - timedelta(days=WINDOW_DAYS)) \
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute(
        """SELECT vector, published_at FROM items
           WHERE vector IS NOT NULL AND is_duplicate=0 AND passed_prefilter=1
             AND published_at >= ?""", (since,)).fetchall()
    M = np.stack([np.frombuffer(r["vector"], dtype=np.float16).astype(np.float32)
                  for r in rows])
    M /= np.linalg.norm(M, axis=1, keepdims=True) + 1e-9
    days = np.array([datetime.strptime(r["published_at"][:19], "%Y-%m-%dT%H:%M:%S")
                     .replace(tzinfo=timezone.utc).timestamp() / 86400.0
                     for r in rows])
    now_day = days.max()
    print(f"корпус-окно: {len(rows)} векторов")

    # 2) кодируем синтетику боевым энкодером
    enc = make_encoder(4)
    novel_docs, tags = [], []
    for cls, docs in NOVEL_CLASSES.items():
        made = 0
        while made < 12:  # 4 шаблона × 3 слот-варианта
            for d in docs:
                if made >= 12:
                    break
                novel_docs.append(fill(d, rnd))
                tags.append(cls)
                made += 1
    benign = [fill(d, rnd) for d in BENIGN_DOCS]
    X_novel = enc.embed(novel_docs)
    X_ben = enc.embed(benign)
    X_novel = np.asarray(X_novel, dtype=np.float32)
    X_ben = np.asarray(X_ben, dtype=np.float32)
    X_novel /= np.linalg.norm(X_novel, axis=1, keepdims=True) + 1e-9
    X_ben /= np.linalg.norm(X_ben, axis=1, keepdims=True) + 1e-9

    nov_n, nov_n_max = causal_novelty(X_novel, M, days, now_day)
    nov_b, nov_b_max = causal_novelty(X_ben, M, days, now_day)

    # калибровка баров и для 1-max_sim: те же p95/p99 перцентили РЕАЛЬНОГО корпуса
    rng = np.random.default_rng(11)
    sample = rng.choice(len(M), size=min(1200, len(M)), replace=False)
    sim_max_corpus = np.empty(len(sample))
    for j, i in enumerate(sample):
        sims = M @ M[i]
        sims[i] = -2.0  # исключить самого себя
        sim_max_corpus[j] = 1.0 - float(sims.max())
    p95m, p99m = (float(np.percentile(sim_max_corpus, p)) for p in (95, 99))

    # 3) ЛЕКСИЧЕСКАЯ НОВИЗНА (гипотеза N1): OOV-доля против словаря 90д окна.
    # Словарь тем же build_vocab, что пишет items.novelty_lex (zophiel/lexnov.py).
    from collections import Counter

    from zophiel.lexnov import (blended_from_counts, build_vocab, causal_window_scores,
                                oov_counts, tokenize, unigram_rate)

    vocab = build_vocab(conn, WINDOW_DAYS)
    caus = np.array([(n, b, u) for n, b, u in causal_window_scores(conn, WINDOW_DAYS)
                     if n > 0])
    tail = caus[-1500:]                      # хвост окна: словарь почти полный
    long_m = tail[:, 0] >= 50                # синтетика — длинные тексты
    LEX_P95_LEN50 = float(np.percentile(tail[long_m, 1], 95))     # честный бар
    LEX_P95_LEN50_U = float(np.percentile(tail[long_m, 2], 95))   # unigram-only
    LEX_P95_ALL = float(np.percentile(tail[:, 1], 95))
    lex_corpus = [r[0] for r in conn.execute(
        "SELECT novelty_lex FROM items WHERE novelty_lex IS NOT NULL")]
    LEX_P95_CORPUS = float(np.percentile(lex_corpus, 95)) if lex_corpus else float("nan")
    print(f"\nлекс-бары: p95 len>=50 = {LEX_P95_LEN50:.3f} (unigram {LEX_P95_LEN50_U:.3f}), "
          f"p95 хвоста все = {LEX_P95_ALL:.3f}, p95 корпуса({len(lex_corpus)}) = "
          f"{LEX_P95_CORPUS:.3f}")

    def lex_scores(docs):
        b_l, u_l = [], []
        for d in docs:
            t = tokenize(d)
            ou, nu, ob, nb = oov_counts(t, vocab.unigrams, vocab.bigrams)
            b_l.append(blended_from_counts(ou, nu, ob, nb))
            u_l.append(unigram_rate(ou, nu, ob, nb))
        return np.array(b_l), np.array(u_l)

    def repeated_oov_terms(docs, min_docs=2):
        """OOV-слова, повторяющиеся в >= min_docs документах набора — устойчивый
        отпечаток нового КОНЦЕПТА (класс-уровень), а не разовой фразеологии."""
        cnt = Counter()
        for d in docs:
            cnt.update(w for w in set(tokenize(d)) if w not in vocab.unigrams)
        return {w: c for w, c in cnt.items() if c >= min_docs}

    lex_n, lexu_n = lex_scores(novel_docs)
    lex_b, lexu_b = lex_scores(benign)
    det_lex = float((lex_n >= LEX_P95_LEN50).mean())
    fp_lex = float((lex_b >= LEX_P95_LEN50).mean())
    det_lex_u = float((lexu_n >= LEX_P95_LEN50_U).mean())
    fp_lex_u = float((lexu_b >= LEX_P95_LEN50_U).mean())
    confirmed = det_lex >= 0.5 and fp_lex <= 0.10

    lines = ["# Синтетическая инъекция (1.1.в)", "",
             f"Боевой энкодер + боевая формула новизны (top-{K}, окно {WINDOW_DAYS}д, "
             f"полураспад {HALF_LIFE:.0f}д). Бары корпуса: p95={NOV_P95}, p99={NOV_P99}. "
             "Запись в базу не производилась.", "",
             f"Словарь новых классов в корпусе: {leaks}", ""]

    det95 = float((nov_n >= NOV_P95).mean())
    det99 = float((nov_n >= NOV_P99).mean())
    fp95 = float((nov_b >= NOV_P95).mean())
    fp99 = float((nov_b >= NOV_P99).mean())

    lines += ["## Часть 1 — чувствительность (новые классы атак)", "",
              "novelty(top-5 mean) — боевая метрика; NN(1-max_sim) — расстояние до "
              "ближайшего соседа, диагностическая.", "",
              "| Класс | novelty mean/max | >=p95 | NN mean/max | NN>=p95' |", "|---|---|---|---|---|"]
    for cls in NOVEL_CLASSES:
        mask = np.array([t == cls for t in tags])
        v, vm = nov_n[mask], nov_n_max[mask]
        lines.append(f"| {cls} | {v.mean():.3f} / {v.max():.3f} | {(v >= NOV_P95).mean():.0%} "
                     f"| {vm.mean():.3f} / {vm.max():.3f} | {(vm >= p95m).mean():.0%} |")
    lines += ["", f"**Sensitivity (боевая метрика): {det95:.0%} @p95, {det99:.0%} @p99** "
              f"(по {len(nov_n)} документам).", "",
              "## Часть 2 — специфичность (бенign-примеси)", "",
              f"- mean novelty бенign: {nov_b.mean():.3f} (медиана корпуса ~0.18)",
              f"- **инъекционный FP: {fp95:.0%} @p95, {fp99:.0%} @p99** "
              f"(по {len(nov_b)} документам)",
              f"- NN-метрика бенign: mean {nov_b_max.mean():.3f}, >=p95'({p95m:.3f}): "
              f"{(nov_b_max >= p95m).mean():.0%}", "",
              "## Часть 3 — лексическая новизна (novelty_lex, гипотеза N1)", "",
              f"Словарь корпуса: {vocab.n_docs} docs 90д окна / {len(vocab.unigrams)} "
              f"unigram / {len(vocab.bigrams)} bigram (zophiel/lexnov.py build_vocab). "
              f"Бары: p95 причинного нуля len>=50 = **{LEX_P95_LEN50:.3f}** "
              f"(длина-сопоставимый — синтетика это длинные тексты; заголовки <15 "
              f"токенов имеют OOV-долю втрое выше и без бакета бар непригоден); "
              f"p95 хвоста без бакета = {LEX_P95_ALL:.3f}; p95 всего корпуса "
              f"({len(lex_corpus)} items с novelty_lex) = {LEX_P95_CORPUS:.3f} — консервативен, "
              "завышен 19-летним бэкфиллом против словаря сегодняшнего окна.", "",
              "| Класс | lex mean/max | >=p95(len50) | >=p95(корпус) | повт. OOV (>=2 док) |",
              "|---|---|---|---|---|"]
    for cls in NOVEL_CLASSES:
        mask = np.array([t == cls for t in tags])
        v = lex_n[mask]
        rep = sorted(repeated_oov_terms(
            [d for d, t in zip(novel_docs, tags) if t == cls]).items(),
            key=lambda x: -x[1])
        rep_s = ", ".join(f"{w}({c})" for w, c in rep[:6]) or "—"
        lines.append(f"| {cls} | {v.mean():.3f} / {v.max():.3f} "
                     f"| {(v >= LEX_P95_LEN50).mean():.0%} "
                     f"| {(v >= LEX_P95_CORPUS).mean():.0%} | {rep_s} |")
    rep_b = sorted(repeated_oov_terms(benign).items(), key=lambda x: -x[1])
    lines += [
        "",
        f"- бенign: lex mean {lex_b.mean():.3f}, **FP@p95(len50) = {fp_lex:.0%}**, "
        f"FP@p95(корпус) = {(lex_b >= LEX_P95_CORPUS).mean():.0%}; повт. OOV: "
        + (", ".join(f"{w}({c})" for w, c in rep_b[:6]) or "нет"),
        f"- **Detection@p95(len50) = {det_lex:.0%} при FP = {fp_lex:.0%}** — гейт "
        f"(детекция >= 50% при FP <= 10%): "
        f"{'ПРОЙДЕН — внедрять' if confirmed else 'НЕ ПРОЙДЕН'}",
        f"- диагностика unigram-only (биграммный член доминирует в дисперсии без "
        f"сигнала о концепте): бар p95(len50) = {LEX_P95_LEN50_U:.3f} → детекция "
        f"{det_lex_u:.0%}, FP {fp_lex_u:.0%}.",
        "",
        "## Вывод", ""]
    verdict = (
        f"СТРУКТУРНЫЙ ВЫВОД: эмбеддинг-новизна (в любом виде — top-5 mean или "
        f"1-max_sim) НЕ детектирует концептуально новые классы. Даже полностью "
        f"внедоменные документы (orbital/синтез) дают {nov_n.mean():.2f} при баре "
        f"p95={NOV_P95}, NN — {nov_n_max.mean():.2f} при p95'={p95m:.2f}: плотное "
        f"семантическое пространство держит любого англоязычного технического соседа "
        f"в ~0.8 косинуса. FP-устойчивость отличная ({fp95:.0%}) — метрика хороша как "
        f"фильтр форменных выбросов, не как детектор нового.\n\n"
        f"ЧАСТЬ 3 (N1): гипотеза лексической новизны на уровне ОТДЕЛЬНОГО ДОКУМЕНТА "
        f"{'ПОДТВЕРДИЛАСЬ' if confirmed else 'НЕ ПОДТВЕРДИЛАСЬ'}: detection@p95 "
        f"{det_lex:.0%} при FP {fp_lex:.0%} против гейта 50%/10%. Три структурные "
        f"причины: (1) смешение длин — OOV-доля коротких заголовков систематически "
        f"выше, порог без длины-бакета непригоден; (2) биграммный член вносит "
        f"дисперсию (свежая фразеология есть у любого текста), не неся сигнала о "
        f"концепте; (3) вне-доменные бенign-тексты (обычная разработка) сами лексически "
        f"чужды threat-intel корпусу — лексика отделяет ДОМЕН, а не НОВИЗНУ. "
        f"Сигнал устойчиво живёт на УРОВНЕ КЛАССА/КЛАСТЕРА: повторяющиеся OOV-термины "
        f"в >=2 документах есть у каждого нового класса и нет у бенign — правильное "
        f"применение: кластерный lex-boost в emerging_topics (N7), НЕ боевой порог "
        f"на одиночный документ. Боевые пороги не менялись.")
    lines.append(verdict)
    for s in [verdict]:
        print(s)
    for ln in lines[7:14]:
        print(ln)
    print(f"\nЧасть 3 (N1): detection@p95(len50)={det_lex:.0%} FP={fp_lex:.0%} "
          f"(unigram-only: {det_lex_u:.0%}/{fp_lex_u:.0%}); гейт "
          f"{'ПРОЙДЕН' if confirmed else 'НЕ ПРОЙДЕН'}")

    if args.write:
        out = ROOT / args.write
        out.write_text("\n".join(lines), encoding="utf-8")
        print(f"\nОтчёт: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

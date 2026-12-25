"""Лексическая новизна (N1): доля вне-словарных токенов/биграмм документа
относительно словаря корпуса (90-дневное окно канонических passed_prefilter items).

Мотивация (docs/synthetic_injection.md): эмбеддинг-новизна (top-5 mean и
1-max_sim) НЕ детектирует концептуально новые классы — плотное семантическое
пространство держит любого англоязычного технического соседа в ~0.8 косинуса.
Гипотеза N1: лексический сигнал (OOV-доля) отделит новые классы от корпуса.

Формула (просто и объяснимо):
  novelty_lex = (oov_unigram + 0.5 * oov_bigram) / (n_unigram + 0.5 * n_bigram)
— взвешенная доля вне-словарных единиц текста; биграмма (пара соседних
токенов, не встречавшаяся в корпусе) весит половину слова: свежая фразеология
слабее свидетельствует о новом концепте, чем свежее слово. Без биграмм формула
вырождается в честную unigram-OOV-долю (её видно в diagnostics).

Токенизация: [a-z][a-z0-9-]{2,} по lower(text); стоп-слова — те же, что в
scripts/emerging_topics.py; токены короче 3 символов отбрасываются самим
регэкспом. Частые слова СОЗНАТЕЛЬНО остаются в словаре: OOV-доля должна
считать редкость честно, «top-500 частых как шум» не выкидываем.

CLI: строит словарь, прогоняет по всем items с vector, пишет items.novelty_lex
(ALTER TABLE при отсутствии, UPDATE пачками с retry при locked DB), печатает
калибровочные перцентили.
"""

from __future__ import annotations

import math
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Tuple

TOKEN_RE = re.compile(r"[a-z][a-z0-9-]{2,}")

# стоп-слова — синхронно с scripts/emerging_topics.py (не несут новизны)
STOPWORDS = frozenset(
    "the a an of to in on for and or with new how why what is are be via using "
    "from at as your you my our it its this that by not can will day days ask show "
    "hn tell best use make built building got after before more most less than "
    "was were has have had been about into out up down over under again".split()
)


def tokenize(text: str) -> List[str]:
    return [t for t in TOKEN_RE.findall((text or "").lower()) if t not in STOPWORDS]


@dataclass(frozen=True)
class CorpusVocab:
    unigrams: frozenset
    bigrams: frozenset          # пары (w1, w2) соседних токенов корпуса
    n_docs: int
    n_tokens: int
    since: str                  # нижняя граница окна ISO


def build_vocab(conn: sqlite3.Connection, since_days: int = 90,
                now: Optional[datetime] = None) -> CorpusVocab:
    """Словарь корпуса: title+body канонических passed_prefilter items за
    последние since_days дней (то же окно, что у продакшн-новизны)."""
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=since_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    uni: set = set()
    bi: set = set()
    n_docs = n_tok = 0
    for r in conn.execute(
        """SELECT title, body FROM items
           WHERE is_duplicate = 0 AND passed_prefilter = 1 AND published_at >= ?""",
        (since,),
    ):
        toks = tokenize((r["title"] or "") + "\n" + (r["body"] or ""))
        uni.update(toks)
        bi.update(zip(toks, toks[1:]))
        n_docs += 1
        n_tok += len(toks)
    return CorpusVocab(frozenset(uni), frozenset(bi), n_docs, n_tok, since)


def lexical_novelty(text: str, vocab: CorpusVocab) -> float:
    """Взвешенная OOV-доля текста против словаря корпуса, [0, 1].
    Пустой (после стоп-слов) текст → 0.0 (новизна не определена)."""
    return blended_from_counts(*oov_counts(tokenize(text), vocab.unigrams, vocab.bigrams))


def oov_counts(toks: List[str], unigrams, bigrams) -> Tuple[int, int, int, int]:
    """(oov_uni, n_uni, oov_bi, n_bi) для уже токенизированного текста."""
    oov_uni = sum(1 for t in toks if t not in unigrams)
    bigrams_list = list(zip(toks, toks[1:]))
    oov_bi = sum(1 for b in bigrams_list if b not in bigrams)
    return oov_uni, len(toks), oov_bi, len(bigrams_list)


def blended_from_counts(oov_uni: int, n_uni: int, oov_bi: int, n_bi: int) -> float:
    denom = n_uni + 0.5 * n_bi
    if denom <= 0:
        return 0.0
    return (oov_uni + 0.5 * oov_bi) / denom


def unigram_rate(oov_uni: int, n_uni: int, oov_bi: int, n_bi: int) -> float:
    return oov_uni / n_uni if n_uni else 0.0


def repeated_oov_terms(texts, vocab: CorpusVocab, min_docs: int = 2) -> dict:
    """OOV-термины (вне словаря корпуса), встречающиеся в >= min_docs текстах
    набора — устойчивый лексический отпечаток НОВОГО КЛАССА/КЛАСТЕРА, а не
    разовой фразеологии одного документа. Возвращает {термин: число документов}.

    Обоснование (docs/synthetic_injection.md Часть 3, docs/lex_cluster.md):
    документный уровень гипотезу не подтвердил (35% @ FP 17%), но повторные
    OOV-термины есть у всех синтетических новых классов и ни у одного benign."""
    cnt: Counter = Counter()
    for text in texts:
        cnt.update(w for w in set(tokenize(text or "")) if w not in vocab.unigrams)
    return {w: c for w, c in cnt.items() if c >= min_docs}


# ---------------------------------------------------------------------------
# Lex-velocity (docs/lex_velocity.md): нормированная свежесть лексики кластера.
# Абсолютный счёт повторных OOV неселективен (97.3% живых кластеров выше уровня
# синтетики, docs/lex_cluster.md): кластеры крупнее синтетики в 100-500 раз,
# а словарь 90д окна самопокрывается 19-летним бэкфиллом. Нормировка: рождения
# терминов — по ВСЕЙ истории published_at, скорость свежих терминов кластера —
# против ЕГО ЖЕ базового притока в предыдущем окне.

HI_INF = "\uffff"          # верхняя граница окна «до конца корпуса» (для сравнения ISO-строк)


def build_first_seen(conn: sqlite3.Connection) -> Tuple[Dict[str, str], str]:
    """Словарь РОЖДЕНИЙ терминов по всей истории published_at: термин -> первая
    дата в корпусе (канонические passed_prefilter, один хронологический проход).
    Каузально по корпусному времени и дёшево (~1с на 130k items). 19-летний
    бэкфилл исключает из «новорождённых» термины архивной эпохи — кавиат
    самопокрытия окна (docs/lex_cluster.md) исчезает, базовый приток корпуса
    падает с ~4.0 до стационарных ~2.4 fresh-терминов/док. Возвращает
    (first_seen, head), head — самая поздняя published_at корпуса."""
    first_seen: Dict[str, str] = {}
    head = ""
    for r in conn.execute(
        """SELECT published_at, title, body FROM items
           WHERE is_duplicate = 0 AND passed_prefilter = 1
             AND published_at IS NOT NULL
           ORDER BY published_at, id"""):
        d = r["published_at"]
        if d > head:
            head = d
        for w in set(tokenize((r["title"] or "") + "\n" + (r["body"] or ""))):
            if w not in first_seen:
                first_seen[w] = d
    return first_seen, head


def fresh_terms_in_window(items: Iterable[Tuple[str, str]], first_seen: Dict[str, str],
                          lo: str, hi: str, min_df: int = 2) -> Tuple[Dict[str, int], int]:
    """fresh-термины кластера в окне [lo, hi): различные термины, РОЖДЁННЫЕ в
    корпусе именно в этом окне (first_seen(w) в [lo, hi)) и встреченные в
    >= min_df items кластера внутри окна. items — (published_at, text).
    Возвращает ({термин: df в кластере}, n_items кластера в окне). Термины без
    даты рождения (графовые items вне passed_prefilter) не считаются fresh —
    консервативно: рождение не определено корпусом."""
    df: Counter = Counter()
    n = 0
    for d, text in items:
        if lo <= d < hi:
            n += 1
            df.update(set(tokenize(text)))
    return {w: c for w, c in df.items()
            if c >= min_df and lo <= first_seen.get(w, HI_INF) < hi}, n


def poisson_sf_ge(k: int, lam: float) -> float:
    """P(X >= k) при X ~ Pois(lam), точный верхний хвост. Для малых счётов
    свежих терминов (K1 ~ 1-9) эмпирический z зашумлён; пуассоновская нижняя
    граница («сколько fresh-терминов W1 можно ожидать от собственной базы B»)
    честнее. Рекуррентно от pmf(k), без scipy."""
    if k <= 0:
        return 1.0
    if lam <= 0:
        return 0.0
    if k < lam:                       # хвост тяжёлый — считаем через CDF от нуля
        pmf = math.exp(-lam)
        cdf = pmf
        for i in range(1, k):
            pmf *= lam / i
            cdf += pmf
        return max(1.0 - cdf, 0.0)
    log_t = k * math.log(lam) - lam - math.lgamma(k + 1)
    t = math.exp(log_t)
    s = t
    i = k
    while True:
        i += 1
        t *= lam / i
        s += t
        if t < 1e-18 * s or i > k + 100000:
            break
    return min(s, 1.0)


def lex_velocity(conn: sqlite3.Connection, cluster_items: dict,
                 w1_days: int = 14, w0_days: int = 76, recent_days: int = 90,
                 live_min_items: int = 5,
                 first_seen: Optional[Dict[str, str]] = None,
                 head: Optional[str] = None) -> Tuple[dict, dict]:
    """z lex-velocity для каждого ЖИВОГО кластера (docs/lex_velocity.md).

    cluster_items: {cluster: [(published_at, text), ...]} — все items кластеров
    графа (is_duplicate=0). Окна по голове корпуса:
      W1 = последние w1_days дней, W0 = предыдущие w0_days;
      rate1 = K1/n1, где K1 = fresh_terms(c, W1), n1 = items кластера в W1;
      B(c) = K0/n0 — собственный базовый приток кластера;
      z(c) = (rate1 - B) / std(rate1 - B по живым кластерам с n1 > 0, ddof=1) —
      эмпирический z: общая шкала для реального графа и синтетики;
      p(c) = P(Pois(B*n1) >= K1) — точный пуассоновский хвост (вторичная метрика).
    Конвенции: B=0 при n0=0 (нет истории — сам отпечаток нового класса); z=None
    при n1=0 (нет свежих items — сигнала быть не может, ниже любого порога).
    Возвращает (stats, meta): stats={cluster: {n, recent, n1, n0, K1, K0,
    rate1, B, z, p, fresh}}, meta={head, w1_lo, w0_lo, std, ...}."""
    if first_seen is None or head is None:
        first_seen, head = build_first_seen(conn)
    head_day = head[:10]
    d0 = datetime.strptime(head_day, "%Y-%m-%d")

    def cut(days: int) -> str:
        return (d0 - timedelta(days=days)).strftime("%Y-%m-%d")

    w1_lo = cut(w1_days)
    w0_lo = cut(w1_days + w0_days)
    recent_lo = cut(recent_days)

    stats: dict = {}
    for c, items in cluster_items.items():
        n_recent = sum(1 for d, _ in items if d >= recent_lo)
        if n_recent < live_min_items:
            continue
        f1, n1 = fresh_terms_in_window(items, first_seen, w1_lo, HI_INF)
        f0, n0 = fresh_terms_in_window(items, first_seen, w0_lo, w1_lo)
        rate1 = len(f1) / n1 if n1 > 0 else None
        base = len(f0) / n0 if n0 > 0 else 0.0
        stats[c] = {
            "n": len(items), "recent": n_recent, "n1": n1, "n0": n0,
            "K1": len(f1), "K0": len(f0), "rate1": rate1, "B": base,
            "diff": (rate1 - base) if rate1 is not None else None,
            "fresh": f1,
        }
    diffs = [s["diff"] for s in stats.values() if s["diff"] is not None]
    if len(diffs) >= 2:
        m = sum(diffs) / len(diffs)
        std = (sum((x - m) ** 2 for x in diffs) / (len(diffs) - 1)) ** 0.5
    else:
        std = float("nan")
    for s in stats.values():
        s["z"] = s["diff"] / std if s["diff"] is not None and std and std > 0 else None
        s["p"] = (poisson_sf_ge(s["K1"], s["B"] * s["n1"])
                  if s["n1"] > 0 else 1.0)
    meta = {"head": head, "head_day": head_day, "w1_lo": w1_lo, "w0_lo": w0_lo,
            "w1_days": w1_days, "w0_days": w0_days, "recent_lo": recent_lo,
            "std": std, "n_diffs": len(diffs), "n_live": len(stats),
            "n_vocab_history": len(first_seen)}
    return stats, meta


def ensure_column(conn: sqlite3.Connection) -> None:
    """items.novelty_lex + индекс (миграция живой БД; в SCHEMA — для новых)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    if "novelty_lex" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN novelty_lex REAL")
        conn.commit()
    conn.execute("CREATE INDEX IF NOT EXISTS idx_items_novelty_lex ON items(novelty_lex)")
    conn.commit()


def _exec_with_retry(fn, attempts: int = 6, wait_s: float = 15.0) -> None:
    """Долгое ожидание при locked DB (maintain каждые 2ч в :00)."""
    for i in range(attempts):
        try:
            fn()
            return
        except sqlite3.OperationalError as e:
            if "locked" in str(e) or "busy" in str(e):
                if i == attempts - 1:
                    raise
                print(f"  БД занята ({e}); жду {wait_s:.0f}с, попытка {i + 2}/{attempts}")
                time.sleep(wait_s)
            else:
                raise


def causal_window_scores(
    conn: sqlite3.Connection, since_days: int = 90
) -> List[Tuple[int, float, float]]:
    """Причинная калибровка «нулевого» распределения: каждый item окна
    scored против словаря строго РАНЕЕ пришедших items того же окна —
    ровно та семантика, что у нового документа в продакшне (словарь = окно
    до его прихода). Возвращает [(n_tokens, blended, unigram_rate)] хронологически.

    Нельзя калиброваться по окну с самозаглядыванием (build_vocab включает
    сами калибруемые items — их OOV тогда тождественный ноль)."""
    since = (datetime.now(timezone.utc) - timedelta(days=since_days)) \
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute(
        """SELECT title, body FROM items
           WHERE vector IS NOT NULL AND is_duplicate = 0 AND passed_prefilter = 1
             AND published_at >= ? ORDER BY published_at, id""",
        (since,),
    )
    uni: set = set()
    bi: set = set()
    out: List[Tuple[int, float, float]] = []
    for r in rows:
        toks = tokenize((r["title"] or "") + "\n" + (r["body"] or ""))
        if toks:
            ou, nu, ob, nb = oov_counts(toks, uni, bi)
            out.append((nu, blended_from_counts(ou, nu, ob, nb), unigram_rate(ou, nu, ob, nb)))
        else:
            out.append((0, 0.0, 0.0))
        uni.update(toks)
        bi.update(zip(toks, toks[1:]))
    return out


def main() -> int:
    import argparse

    import numpy as np

    from zophiel.db import connect

    ap = argparse.ArgumentParser(description="Лексическая новизна (N1): items.novelty_lex")
    ap.add_argument("--since-days", type=int, default=90)
    ap.add_argument("--batch", type=int, default=2000)
    ap.add_argument("--write", help="путь md-отчёта калибровки (docs/lexnov.md)")
    args = ap.parse_args()

    conn = connect()  # busy_timeout=60s уже в connect()
    try:
        ensure_column(conn)
        t0 = time.time()
        vocab = build_vocab(conn, args.since_days)
        print(f"словарь: {vocab.n_docs} docs / {len(vocab.unigrams)} unigram / "
              f"{len(vocab.bigrams)} bigram / {vocab.n_tokens} токенов "
              f"({time.time() - t0:.1f}с, окно с {vocab.since})")

        # 1) прогон по всем items с vector (keyset-пагинация по id — безопасно
        #    interleaving с maintain; UPDATE пачками с commit и retry)
        memo: dict = {}
        total = done = 0
        last_id = 0
        t0 = time.time()
        while True:
            rows = conn.execute(
                "SELECT id, title, body FROM items "
                "WHERE vector IS NOT NULL AND id > ? ORDER BY id LIMIT ?",
                (last_id, args.batch),
            ).fetchall()
            if not rows:
                break
            updates = []
            for r in rows:
                toks = tokenize((r["title"] or "") + "\n" + (r["body"] or ""))
                ou = nu = ob = nb = 0
                for t in toks:
                    hit = memo.get(t)
                    if hit is None:
                        hit = t in vocab.unigrams
                        memo[t] = hit
                    if not hit:
                        ou += 1
                    nu += 1
                for b in zip(toks, toks[1:]):
                    if b not in vocab.bigrams:
                        ob += 1
                    nb += 1
                updates.append((blended_from_counts(ou, nu, ob, nb), r["id"]))
                last_id = r["id"]

            def _batch_write(u=updates):
                conn.executemany("UPDATE items SET novelty_lex = ? WHERE id = ?", u)
                conn.commit()

            _exec_with_retry(_batch_write)
            done += len(updates)
            if done // args.batch % 10 == 0:
                print(f"  {done} items, {time.time() - t0:.0f}с", flush=True)
        total = done
        print(f"обновлено items.novelty_lex: {total} ({time.time() - t0:.0f}с)")

        # 2) калибровка: корпус (все с vector) и причинное окно по бакетам длины
        arr = np.array([r[0] for r in conn.execute(
            "SELECT novelty_lex FROM items WHERE novelty_lex IS NOT NULL")])
        pct = {p: float(np.percentile(arr, p)) for p in (50, 90, 95, 99)}
        print(f"корпус n={len(arr)}: " + " ".join(f"p{p}={v:.4f}" for p, v in pct.items()))

        caus = causal_window_scores(conn, args.since_days)
        tail = caus[-1500:]  # хвост окна: словарь почти полный = семантика «сейчас»
        carr = np.array([(n, b, u) for n, b, u in tail if n > 0])
        buckets = {"все": carr,
                   "len<15 (заголовки)": carr[carr[:, 0] < 15],
                   "len15-49": carr[(carr[:, 0] >= 15) & (carr[:, 0] < 50)],
                   "len>=50 (тексты)": carr[carr[:, 0] >= 50]}
        lines = [
            "# Лексическая новизна (novelty_lex, N1)", "",
            "novelty_lex = (OOV_unigram + 0.5*OOV_bigram) / (n_unigram + 0.5*n_bigram) — "
            "взвешенная доля вне-словарных единиц против словаря корпуса "
            f"({args.since_days}д окно, канонические passed_prefilter, "
            "title+body; стоп-слова как в emerging_topics.py, частые слова "
            "сохранены в словаре намеренно).", "",
            f"Словарь: {vocab.n_docs} документов / {vocab.n_tokens} токенов / "
            f"{len(vocab.unigrams)} уникальных unigram / {len(vocab.bigrams)} bigram "
            f"(окно с {vocab.since}). Прогнано по всем items с vector: {total}.", "",
            "## Калибровка по корпусу (все {n} items с vector)".format(n=len(arr)), "",
            "| p50 | p90 | p95 | p99 |", "|---|---|---|---|",
            f"| {pct[50]:.4f} | {pct[90]:.4f} | **{pct[95]:.4f}** | {pct[99]:.4f} |", "",
            "Корпус содержит 19 лет бэкфилла (2007-2026) — старые документы "
            "сравниваются со словарём СЕГОДНЯШНЕГО окна, их OOV завышена дрейфом "
            "словаря; этот бар консервативен (завышен) для детекции.", "",
            "## Причинная калибровка «нуля» (хвост 90д окна, последние 1500 items)", "",
            "Каждый item scored против словаря строго ранее пришедших items окна — "
            "семантика продакшна. Бакеты длины обязательны: у коротких заголовков "
            "OOV-доля систематически выше (мало токенов — каждое слово весит много).", "",
            "| Бакет | n | blended p50/p95/p99 | unigram p50/p95/p99 |",
            "|---|---|---|---|",
        ]
        bstats = {}
        for name, b in buckets.items():
            if len(b) < 20:
                continue
            bp = [float(np.percentile(b[:, 1], p)) for p in (50, 95, 99)]
            up = [float(np.percentile(b[:, 2], p)) for p in (50, 95, 99)]
            bstats[name] = (bp, up, len(b))
            lines.append(
                f"| {name} | {len(b)} | {bp[0]:.3f} / **{bp[1]:.3f}** / {bp[2]:.3f} "
                f"| {up[0]:.3f} / **{up[1]:.3f}** / {up[2]:.3f} |")
            print(f"  {name:20s} n={len(b):4d} blended p50/p95/p99 = "
                  f"{bp[0]:.3f}/{bp[1]:.3f}/{bp[2]:.3f} | unigram "
                  f"{up[0]:.3f}/{up[1]:.3f}/{up[2]:.3f}")
        lines += ["",
                  "Бар для синтетической инъекции (длинные документы-тексты): "
                  "len>=50, см. docs/synthetic_injection.md Часть 3.", ""]
        if args.write:
            from pathlib import Path

            out = Path(__file__).resolve().parents[1] / args.write
            out.write_text("\n".join(lines), encoding="utf-8")
            print(f"Отчёт: {out}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())

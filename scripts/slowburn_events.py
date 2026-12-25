#!/usr/bin/env python3
"""Slow-burn тестовый набор (ответ на «Риск №2»: выборка сюрпризов структурно
не даёт положительных результатов НИКАКОМУ методу).

Отбор НЕ ручной: тема попадает в финальный набор только если САМА БАЗА
подтверждает медленное нарастание — рост паттерн-потока в 90д до пика >= 1.5x
против предыдущих 90д при объёме >= 10, и >= 2 уникальных источников до пика.

Два набора, ДВА РАЗНЫХ ВОПРОСА (не схлопывать):
  SURPRISE-15 (backtest_events): «предсказуемы ли громкие 0-day сюрпризы» —
    ответ уже получен: нет, ни одним текстовым методом (0/15 везде).
  SLOW-BURN-N: «ловит ли система медленно нарастающие темы ДО пика» — тестируем
    здесь боевым momentum-предикатом (cutoff <= D_peak, пороги продакшна).

  python scripts/slowburn_events.py [--write docs/slowburn.md]
"""

import argparse
import statistics
from datetime import date, timedelta

from common import ROOT  # noqa: F401

# (тема, дата ПИКА D — когда тема стала громкой, паттерны)
CANDIDATES = [
    ("RaaS перед Colonial", "2021-05-07",
     ["ransomware-as-a-service", "ransomware affiliate", "conti ransomware"]),
    ("Supply-chain/SBOM перед EO14028", "2021-05-12",
     ["supply chain", "sbom", "software bill"]),
    ("RaaS/Conti на пике утечек", "2022-02-28",
     ["conti leaks", "conti ransomware", "ransomware gang"]),
    ("Infostealer перед Snowflake-волной", "2024-05-30",
     ["infostealer", "credentials stealer", "stolen credentials"]),
    ("Agentic AI security", "2026-01-16",
     ["agentic", "ai agent security", "llm agent"]),
    ("MCP security", "2026-02-20",
     ["model context protocol", "mcp server", "mcp security"]),
    ("Watermarking перед EU AI Act", "2026-08-02",
     ["watermarking", "watermark ai", "ai content marking"]),
    ("K8s/containers перед Unit42-пиком", "2026-09-29",
     ["kubernetes security", "container escape", "operator security"]),
    ("Netscaler/Citrix волна", "2026-09-25",
     ["netscaler", "citrix bleed", "gateway vulnerability"]),
    ("LLM-промпт-инъекции", "2025-06-10",
     ["prompt injection", "indirect prompt", "llm jailbreak"]),
    ("Malicious PyPI/NPM пакеты", "2023-09-30",
     ["malicious pypi", "typosquatting", "malicious npm", "malicious package"]),
    ("LLM-jailbreak исследования", "2024-07-01",
     ["jailbreak", "jailbreaking", "red teaming llm"]),
    ("eBPF offensive", "2024-03-01",
     ["ebpf backdoor", "ebpf rootkit", "ebpf security"]),
    ("CI/CD pipeline attacks", "2023-10-01",
     ["github actions secrets", "ci/cd pipeline attack", "pipeline secrets",
      "supply chain attack github"]),
    ("Post-quantum миграция", "2024-08-13",
     ["post-quantum", "kyber", "ml-kem", "quantum-resistant"]),
    ("MFA fatigue/vishing", "2022-09-15",
     ["mfa fatigue", "push bombing", "vishing", "mfa bombing"]),
    ("Passkeys принятие", "2023-05-08",
     ["passkey", "passkeys", "passwordless webauthn"]),
    ("ESXi/hypervisor ransomware", "2023-02-05",
     ["esxi ransomware", "hypervisor ransomware", "esxiargs"]),
    ("Model poisoning/HF", "2024-09-01",
     ["model poisoning", "huggingface backdoor", "malicious model", " poisoned model"]),
    ("Container escape", "2024-01-01",
     ["container escape", "runc escape", "container breakout"]),
]


def iso(d):
    return d if isinstance(d, date) else date.fromisoformat(d)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", default="docs/slowburn.md")
    args = ap.parse_args()

    import sqlite3

    from backtest_events import momentum_fires, stream_counts
    from zophiel import config

    conn = sqlite3.connect(config.db_path())
    conn.row_factory = sqlite3.Row

    lines = ["# Slow-burn набор: нарастающие темы против пика", "",
             "Само-валидация: в набор попадают только темы с измеренным ростом "
             "90д-до-пика >= x1.5 против предыдущих 90д, объёмом >= 10 и >= 2 "
             "уникальными источниками до пика. Затем — КАУЗАЛЬНЫЙ тест боевым "
             "momentum-предикатом (пороги продакшна: cnt30>=8, x1.8).", "",
             f"{'Тема':<34}{'пик':<11}{'90д':>5}{'база':>7}{'рост':>7}{'U1':>4}"
             f"{'квал':>6}{'MOM':>6}"]
    qualified, fired = [], []
    for name, peak, pats in CANDIDATES:
        d = iso(peak)
        days = stream_counts(conn, pats, d, upto_inclusive=False)  # строго < D
        pre90 = sum(1 for x in days
                    if (d - timedelta(days=90)).isoformat() <= x < d.isoformat())
        prev90 = sum(1 for x in days
                     if (d - timedelta(days=180)).isoformat() <= x
                     < (d - timedelta(days=90)).isoformat())
        u1 = len({r[0] for r in conn.execute(
            f"""SELECT DISTINCT i.first_source_id FROM items i
                WHERE i.is_duplicate=0 AND i.passed_prefilter=1
                  AND i.published_at < '{peak}' AND i.published_at >= '{
                      (d - timedelta(days=90)).isoformat()}'
                  AND ({" OR ".join(f"lower(i.title) LIKE '%{x}%'" for x in pats)})""")})
        growth = pre90 / max(prev90, 1)
        ok = pre90 >= 10 and growth >= 1.5 and u1 >= 2
        fired_flag, _, cnt30, _ = momentum_fires(days, d) if days else (False, 0, 0, 0)
        s = (f"{name:<34}{peak:<11}{pre90:>5}{prev90:>7}{growth:>7.1f}{u1:>4}"
             f"{'ДА' if ok else 'нет':>6}{'ОГОНЬ' if fired_flag else '—':>7}")
        print(s)
        lines.append(s)
        if ok:
            qualified.append((name, peak, growth, fired_flag))
            if fired_flag:
                fired.append(name)

    hit_rate = len(fired) / len(qualified) if qualified else 0
    verdict_slow = ("ветка A ДОКАЗЫВАЕТ ценность — ловит нарастающие темы "
                    "до пика боевыми порогами" if hit_rate > 0 else
                    "даже на нарастающих темах боевой порог не срабатывает "
                    "до пика — ценность ветки A ограничена")
    summary = [
        "```", "",
        "## Итог",
        f"- Квалифицированы как slow-burn (рост подтверждён базой): "
        f"**{len(qualified)}/{len(CANDIDATES)}**.",
        f"- Боевой momentum каузально (данные строго < D_пика): "
        f"**{len(fired)}/{len(qualified)}** = {hit_rate:.0%}.",
        "",
        "## Интерпретация (два вывода, не схлопывать)",
        "- SURPRISE-набор (backtest_events): текст НЕ предсказывает необнаружимые "
        "сюжпризы — 0/15 всеми методами; это свойство событий, не брак.",
        f"- SLOW-BURN-набор (этот): {verdict_slow}.",
        "",
        "Оба набора передаются в П3 (LLM-этап) раздельно: негативный контроль — "
        "бенign-темы из synthetic_injection, промпты без CVE/имён продуктов.",
    ]
    for s in summary:
        print(s)
        lines.append(s)

    if args.write:
        out = ROOT / args.write
        out.write_text("\n".join(lines), encoding="utf-8")
        print(f"\nОтчёт: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

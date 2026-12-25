#!/usr/bin/env python3
"""Сборка архива отчётов Zophiel (N8): одна команда — свежий zip с доками и пруфами.

  python scripts/build_report_archive.py [--out ~/Downloads/analitics]
"""

import argparse
import csv
import shutil
import tempfile
import zipfile
from datetime import date
from pathlib import Path

from common import ROOT  # noqa: F401

DOCS = [
    "backtest.md", "retrotests.md", "validation.md", "roadmap.md",
    "alert_quality.md", "classifier_audit.md", "synthetic_injection.md",
    "lexnov.md", "lex_cluster.md", "lex_velocity.md", "night_log.md",
    "night_plan.md", "morning_digest.md",
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT.parent))
    args = ap.parse_args()

    stamp = date.today().isoformat()
    stage = Path(tempfile.mkdtemp(prefix="zophiel_delivery_"))
    proofs = stage / "proofs"
    (proofs / "success_cases").mkdir(parents=True)
    (proofs / "registries").mkdir(parents=True)
    (proofs / "runs").mkdir(parents=True)

    import sqlite3

    conn = sqlite3.connect(ROOT / "data" / "zophiel.db")
    conn.row_factory = sqlite3.Row
    staging = stage.resolve()

    def safe_csv_path(name: str) -> Path:
        if "/" in name or "\\" in name or ".." in name:
            raise SystemExit("path guard")
        target = (stage / name).resolve()
        if not target.is_relative_to(staging):
            raise SystemExit("path guard")
        return target

    alerts_csv = safe_csv_path("alerts_export.csv")
    alerts_query = "SELECT created_at, status, source_type, title FROM alerts WHERE id > ?"
    alerts_csv.write_text(
        "created_at,status,source_type,title\n"
        + "".join(
            ",".join('"' + str(c).replace('"', '""')[:120] + '"'
                     for c in (r["created_at"], r["status"], r["source_type"], r["title"]))
            + "\n"
            for r in conn.execute(alerts_query, (0,))),
        encoding="utf-8")
    runs_csv = safe_csv_path("run_metrics_last50.csv")
    runs_query = "SELECT started_at, stage, items_seen, items_new, errors, notes FROM run_metrics WHERE id > ? LIMIT ?"
    runs_csv.write_text(
        "started_at,stage,items_seen,items_new,errors,notes\n"
        + "".join(
            ",".join('"' + str(c).replace('"', '""') + '"'
                     for c in (r["started_at"], r["stage"], r["items_seen"],
                               r["items_new"], r["errors"], r["notes"]))
            + "\n"
            for r in conn.execute(runs_query, (0, 50))),
        encoding="utf-8")
    stats = {
        "items": conn.execute("SELECT COUNT(*) FROM items").fetchone()[0],
        "canon": conn.execute(
            "SELECT COUNT(*) FROM items WHERE is_duplicate=0").fetchone()[0],
        "vectors": conn.execute(
            "SELECT COUNT(*) FROM items WHERE vector IS NOT NULL").fetchone()[0],
        "sources_ok": conn.execute(
            "SELECT COUNT(*) FROM sources WHERE enabled=1 AND last_status NOT LIKE 'error%'"
        ).fetchone()[0],
        "cve_facts": conn.execute("SELECT COUNT(*) FROM cve_facts").fetchone()[0],
        "kev": conn.execute(
            "SELECT COUNT(*) FROM cve_facts WHERE kev_date IS NOT NULL").fetchone()[0],
        "alerts": conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0],
    }
    conn.close()

    (stage / "stats.json").write_text(
        __import__("json").dumps(stats, indent=1, ensure_ascii=False))
    n_docs = 0
    for d in DOCS:
        src = ROOT / "docs" / d
        if src.exists():
            shutil.copy(src, proofs / d)
            n_docs += 1
    n_cases = 0
    for src in (ROOT / "docs" / "success_cases").glob("*.md"):
        shutil.copy(src, proofs / "success_cases" / src.name)
        n_cases += 1
    for reg in ("registry.json", "embeddings_registry.json"):
        src = ROOT / "models" / reg
        if src.exists():
            shutil.copy(src, proofs / "registries" / reg)

    out = Path(args.out) / f"zophiel_report_{stamp}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(stage.rglob("*")):
            z.write(p, p.relative_to(stage.parent))
    print(f"архив: {out} ({out.stat().st_size // 1024} КБ); доков {n_docs}, "
          f"кейсов {n_cases}, items {stats['items']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

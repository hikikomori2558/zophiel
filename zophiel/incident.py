"""Сборка оперативного досье-пакета по горячей угрозе (расширение ТЗ по запросу оператора).

Триггер — схождение веток: CVE из текстового радара попал в KEV / EPSS-скачок /
волна IOC ThreatFox. Пакет = REPORT.md + data.json + nuclei-шаблоны детекции (официальный
репозиторий ProjectDiscovery) + IOC + релевантные источники, упаковано в zip для
молниеносной пересылки сисадминам/девопсам клиентов.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from . import config
from .collector.base import utcnow


def _cfg() -> Dict:
    return config.settings().get("incidents", {})


def ensure_templates(force: bool = False) -> Optional[Path]:
    """Однократная загрузка официального nuclei-templates (детекционные шаблоны)."""
    inc = _cfg()
    tdir = config.ROOT / inc.get("templates_dir", "third_party/nuclei-templates")
    marker = tdir / ".ok"
    if marker.exists() and not force:
        return tdir
    tdir.parent.mkdir(parents=True, exist_ok=True)
    url = inc.get(
        "templates_url",
        "https://codeload.github.com/projectdiscovery/nuclei-templates/tar.gz/refs/heads/main",
    )
    tgz = tdir.parent / "nuclei-templates.tar.gz"
    print(f"Загрузка nuclei-templates: {url}")
    subprocess.run(["curl", "-sSL", "--max-time", "600", "-o", str(tgz), url], check=True)
    tmp = tdir.parent / "nuclei-templates.extract"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    subprocess.run(["tar", "xzf", str(tgz), "-C", str(tmp), "--strip-components=1"], check=True)
    if tdir.exists():
        shutil.rmtree(tdir)
    tmp.rename(tdir)
    tgz.unlink(missing_ok=True)
    marker.write_text(utcnow())
    n = sum(1 for _ in tdir.rglob("*.yaml"))
    print(f"nuclei-templates готов: {n} шаблонов в {tdir}")
    return tdir


def find_templates(cve: str, tdir: Path) -> List[Path]:
    """Шаблоны детекции под CVE: точное имя и упоминание в теле шаблона."""
    hits = list(tdir.rglob(f"{cve}.yaml")) + list(tdir.rglob(f"{cve}.yml"))
    if not hits:
        year = cve.split("-")[1]
        sub = tdir / "cves" / year
        if sub.exists():
            grep = subprocess.run(
                ["grep", "-rl", "--include=*.yaml", cve, str(sub)],
                capture_output=True, text=True,
            )
            hits = [Path(p) for p in grep.stdout.splitlines()[:5]]
    return sorted(set(hits))[:5]


def build_cve_incident(conn, cve: str, trigger: str) -> Optional[Path]:
    """Досье по CVE: таймлайн, источники, шаблоны, IOC -> каталог + zip в outbox."""
    inc = _cfg()
    fact = conn.execute("SELECT * FROM cve_facts WHERE cve = ?", (cve,)).fetchone()
    if not fact:
        return None

    items = conn.execute(
        """SELECT i.title, i.url_norm, i.published_at, s.name AS src, i.novelty
           FROM enrichment e JOIN items i ON i.id = e.item_id
             JOIN sources s ON s.id = i.first_source_id
           WHERE e.cve = ? AND i.is_duplicate = 0 AND i.passed_prefilter = 1
           ORDER BY i.published_at DESC LIMIT 12""",
        (cve,),
    ).fetchall()
    first_text = conn.execute(
        """SELECT MIN(i.published_at) FROM enrichment e JOIN items i ON i.id = e.item_id
           WHERE e.cve = ? AND i.is_duplicate = 0 AND i.passed_prefilter = 1""",
        (cve,),
    ).fetchone()[0]

    # ThreatFox: IOC-семейства сегодняшнего дня, связанные с CVE (поле cve в экспорте
    # мы не храним — берём топ-семейства суток как контекст кампании)
    tf_top = conn.execute(
        "SELECT series, value FROM telemetry_series WHERE series LIKE 'tf.%' "
        "AND ts = date('now') ORDER BY value DESC LIMIT 5"
    ).fetchall()

    tdir = config.ROOT / inc.get("templates_dir", "third_party/nuclei-templates")
    templates: List[Path] = find_templates(cve, tdir) if tdir.exists() else []

    day = utcnow()[:10]
    slug = cve.replace(":", "-")
    case_dir = config.ROOT / inc.get("dir", "incidents") / f"{day}_{slug}"
    if case_dir.exists():
        shutil.rmtree(case_dir)
    (case_dir / "nuclei").mkdir(parents=True)

    for t in templates:
        shutil.copy2(t, case_dir / "nuclei" / t.name)
    (case_dir / "iocs_threatfox.txt").write_text(
        "\n".join(f"# {r['series'][3:]}: {r['value']:.0f} свежих IOC за {day}" for r in tf_top)
        or f"# нет данных ThreatFox на {day}",
        encoding="utf-8",
    )

    timeline = [
        f"- Первый текстовый сигнал в корпусе: {(first_text or '—')[:10]}",
        f"- KEV (подтверждена эксплуатация): {fact['kev_date'] or '—'}",
        f"- EPSS сейчас: {fact['epss'] if fact['epss'] is not None else '—'}"
        + (f" (дельта за сутки {fact['epss_delta']:+.3f})" if fact["epss_delta"] is not None else ""),
        f"- Триггер пакета: {trigger}",
    ]
    detection_section = (
        [f"## Детекция (nuclei-шаблоны: {len(templates)})",
         "Проверка своих perimeter/парка: `nuclei -t nuclei/ -u https://цель` "
         "(шаблоны из архива, официальные ProjectDiscovery)."] if templates else
        ["## Детекция",
         "Официального nuclei-шаблона в репозитории не найдено — проверять по признакам"
         " из статей ниже."]
    )
    report = [
        f"# ОПЕРАТИВНЫЙ ПАКЕТ: {cve}",
        "",
        f"**{fact['kev_desc'] or 'Продукт уточнить по ссылке NVD'}**",
        "",
        "## Признаки активной эксплуатации (фиксация момента «пошли сканы»)",
        *timeline,
        "",
        "## Ссылки для проверки и патчей",
        f"- NVD: https://nvd.nist.gov/vuln/detail/{cve}",
        "- CISA KEV: https://www.cisa.gov/known-exploited-vulnerabilities-catalog",
        f"- OSV: https://osv.dev/vulnerability/{cve}",
        "",
        *detection_section,
        "",
        f"## Источники ({len(items)} релевантных materials)",
    ]
    for r in items:
        report.append(f"- [{r['published_at'][:10]}] [{r['src']}] {(r['title'] or '')[:100]} "
                      f"→ {r['url_norm']}")
    tf_lines = [f"- {r['series'][3:]}: {r['value']:.0f} свежих IOC" for r in tf_top] \
        or ["- нет данных за сутки"]
    report += [
        "",
        "## Контекст кампании ThreatFox (топ семейств суток)",
        *tf_lines,
        "",
        "---",
        f"Сгенерировано Zophiel {utcnow()} | автоматический пакет, проверить данные перед"
        " рассылкой клиентам.",
    ]
    (case_dir / "REPORT.md").write_text("\n".join(report), encoding="utf-8")

    data = {
        "cve": cve, "trigger": trigger, "generated_at": utcnow(),
        "kev_date": fact["kev_date"], "epss": fact["epss"], "epss_delta": fact["epss_delta"],
        "kev_desc": fact["kev_desc"], "first_text": first_text,
        "nuclei_templates": [t.name for t in templates],
        "items": [dict(r) for r in items],
        "threatfox_top": [dict(r) for r in tf_top],
    }
    (case_dir / "data.json").write_text(json.dumps(data, ensure_ascii=False, indent=1),
                                        encoding="utf-8")

    outbox = config.ROOT / inc.get("outbox", "outbox")
    outbox.mkdir(parents=True, exist_ok=True)
    zip_path = outbox / f"{day}_{slug}_hot.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(case_dir.rglob("*")):
            if p.is_file():
                z.write(p, p.relative_to(case_dir.parent))
    print(f"Пакет собран: {zip_path} ({zip_path.stat().st_size} б)")
    return zip_path

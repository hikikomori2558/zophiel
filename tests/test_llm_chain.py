"""Тесты анти-отбора проспективного лога (hash-chain + run-manifest).

Проверяют три свойства, защищающие от cherry-picking ДО записи:
1. record без предобъявленного triage_run отклоняется;
2. повторная запись того же прогона отклоняется;
3. частичный/чужой набор ответов отклоняется;
4. неписанный прогон виден аудитором как сирота.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import llm_triage as lt  # noqa: E402


@pytest.fixture()
def chain(tmp_path, monkeypatch):
    monkeypatch.setattr(lt, "TRIAGE_DIR", tmp_path)
    monkeypatch.setattr(lt, "VERDICTS", tmp_path / "verdicts.jsonl")
    lt.VERDICTS.write_text("", encoding="utf-8")
    return tmp_path


def _answers(path, ids, novel=None):
    rows = [{"alert_id": i, "is_novel_idea": novel if novel is not None else 0,
             "confidence": 0.9, "one_line_reason": "t"} for i in ids]
    Path(path).write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def _declare_run(chain, ids):
    lt._append({"type": "triage_run", "ts": lt._now(),
                "run_id": "run-test", "alert_ids": sorted(ids),
                "packets_sha256": "x" * 64})


def test_record_requires_declared_run(chain):
    _answers(chain / "a.jsonl", [901, 902])
    assert lt.record(str(chain / "a.jsonl")) == 1  # ОТКАЗ


def test_full_run_then_double_rejected(chain):
    lt.ensure_genesis()
    _declare_run(chain, [901, 902])
    _answers(chain / "a.jsonl", [901, 902])
    assert lt.record(str(chain / "a.jsonl")) == 0
    assert lt.record(str(chain / "a.jsonl")) == 1  # повтор запрещён


def test_partial_set_rejected(chain):
    lt.ensure_genesis()
    _declare_run(chain, [901, 902])
    _answers(chain / "a.jsonl", [901])  # только половина
    assert lt.record(str(chain / "a.jsonl")) == 1


def test_foreign_set_rejected(chain):
    lt.ensure_genesis()
    _declare_run(chain, [901, 902])
    _answers(chain / "a.jsonl", [901, 902, 903])  # подмешан чужой
    assert lt.record(str(chain / "a.jsonl")) == 1


def test_orphan_run_visible_in_audit(chain):
    lt.ensure_genesis()
    _declare_run(chain, [901])  # объявлен, результата не будет
    assert lt.audit() == 1  # сирота видна
    lines = lt.VERDICTS.read_text()
    assert "triage_run" in lines


def test_verify_detects_edit(chain):
    lt.ensure_genesis()
    _declare_run(chain, [901])
    _answers(chain / "a.jsonl", [901])
    lt.record(str(chain / "a.jsonl"))
    # правка задним числом
    lines = lt.VERDICTS.read_text().splitlines()
    rec = json.loads(lines[-1])
    rec["n_verdicts"] = 99
    lines[-1] = json.dumps(rec, ensure_ascii=False)
    lt.VERDICTS.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert lt.verify() == 1

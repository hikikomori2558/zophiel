import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zophiel.pipeline.prefilter import Prefilter

KW = {
    "include": [r"prompt injection", r"\bcve-\d{4}-\d{4,7}\b"],
    "exclude": [r"hiring"],
}


def test_tier1_passes_without_keywords():
    pf = Prefilter(KW)
    ok, reason = pf.decide("Random product update", "no security terms here", tier=1)
    assert ok and reason == "tier1"


def test_include_keyword_passes_tier2():
    pf = Prefilter(KW)
    ok, reason = pf.decide("New attack", "uses prompt injection via tools", tier=2)
    assert ok and reason.startswith("kw:")


def test_cve_regex():
    pf = Prefilter(KW)
    ok, _ = pf.decide("Escalation", "patched CVE-2021-44228 in log4j", tier=2)
    assert ok


def test_exclude_blocks_even_with_include():
    pf = Prefilter(KW)
    ok, reason = pf.decide("We are hiring", "prompt injection researcher", tier=2)
    assert not ok and reason.startswith("blocked:")


def test_no_keyword_fails_tier2():
    pf = Prefilter(KW)
    ok, reason = pf.decide("Cats", "nothing relevant", tier=2)
    assert not ok and reason == "no_keyword"

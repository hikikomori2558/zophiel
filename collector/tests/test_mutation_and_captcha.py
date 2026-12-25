"""Тесты: капча-маршрутизация, лестница мутаций, пул-менеджер (docker-стаб)."""

from __future__ import annotations

import json

import pytest

from scraper_orchestration.captcha.base import CaptchaKind, solve, solver_status
from scraper_orchestration.mutation.manager import MutationManager


# ---------- captcha ----------

@pytest.mark.asyncio
async def test_rate_limit_is_not_a_captcha_problem() -> None:
    res = await solve(CaptchaKind.RATE_LIMIT)
    assert res.ok is False
    assert "rate_limit" in res.detail


@pytest.mark.asyncio
async def test_image_without_solvers_fails_closed(monkeypatch) -> None:
    # ни OCR, ни remote недоступны
    import scraper_orchestration.captcha.base as base

    monkeypatch.setattr(base, "_local_ocr", lambda: None)
    monkeypatch.setattr(base, "_remote", lambda: None)
    res = await solve(CaptchaKind.IMAGE, image_bytes=b"x")
    assert res.ok is False


@pytest.mark.asyncio
async def test_local_ocr_used_first_for_image(monkeypatch) -> None:
    import scraper_orchestration.captcha.base as base

    class FakeOcr:
        name = "fake_ocr"

        def available(self):
            return True

        async def solve_image(self, b):
            return base.CaptchaSolution(ok=True, text="ab12", solver=self.name)

        async def solve_token(self, *a, **k):
            return base.CaptchaSolution(ok=False)

    calls = {"remote": 0}

    class FakeRemote:
        name = "fake_remote"

        def available(self):
            return True

        async def solve_image(self, b):
            calls["remote"] += 1
            return base.CaptchaSolution(ok=True, solver=self.name)

        async def solve_token(self, *a, **k):
            return base.CaptchaSolution(ok=False)

    monkeypatch.setattr(base, "_local_ocr", lambda: FakeOcr())
    monkeypatch.setattr(base, "_remote", lambda: FakeRemote())
    res = await solve(CaptchaKind.IMAGE, image_bytes=b"x")
    assert res.ok and res.solver == "fake_ocr" and calls["remote"] == 0


@pytest.mark.asyncio
async def test_remote_requires_key(monkeypatch) -> None:
    monkeypatch.delenv("CAPTCHA_API_KEY", raising=False)
    from scraper_orchestration.captcha.remote_api import RemoteApiSolver

    assert RemoteApiSolver().available() is False


# ---------- mutation manager ----------

@pytest.fixture()
def mgr(tmp_path):
    return MutationManager(tmp_path / "state.json",
                           proxy_url="socks5://127.0.0.1:20170",
                           pool_urls=["http://127.0.0.1:64501"])


def test_ladder_escalates_and_caps(mgr) -> None:
    assert mgr.level_name("src") == "direct"
    for expected in ("proxy", "camoufox", "camoufox_captcha"):
        lvl = mgr.escalate("src", "403")
        assert mgr.level_name("src") == expected
    # выше некуда
    mgr.escalate("src", "403")
    assert mgr.level_name("src") == "camoufox_captcha"


def test_mutation_adds_identity_by_level(mgr) -> None:
    m0 = mgr.mutation_for("s2")
    assert m0["level"] == "direct" and "proxy_url" not in m0
    mgr.escalate("s2", "429")
    m1 = mgr.mutation_for("s2")
    assert m1["proxy_url"] == "socks5://127.0.0.1:20170"
    mgr.escalate("s2", "cf-chl")
    m2 = mgr.mutation_for("s2")
    assert m2["camoufox_url"].startswith("http://127.0.0.1:645")
    mgr.escalate("s2", "captcha")
    m3 = mgr.mutation_for("s2")
    assert m3["solve_captcha"] is True


def test_success_streak_deescalates(mgr) -> None:
    mgr.escalate("s3", "403")
    for _ in range(20):
        mgr.report_success("s3")
    assert mgr.level_name("s3") == "direct"


def test_state_survives_reload(mgr, tmp_path) -> None:
    mgr.escalate("s4", "403")
    mgr2 = MutationManager(tmp_path / "state.json")
    assert mgr2.level_name("s4") == "proxy"


def test_summary(mgr) -> None:
    mgr.escalate("a", "403")
    mgr.escalate("b", "429")
    mgr.escalate("b", "429")
    s = mgr.summary()
    assert s["sources"] == 2
    assert s["by_level"]["proxy"] == 1 and s["by_level"]["camoufox"] == 1


# ---------- camoufox pool manager (docker стаб) ----------

def test_pool_cycle_restarts_dead_container(monkeypatch, tmp_path) -> None:
    import scripts.camoufox_pool as pool

    monkeypatch.setattr(pool, "TELEMETRY", tmp_path / "tel.jsonl")
    monkeypatch.setattr(pool, "inspect", lambda c: {"status": "exited"})
    monkeypatch.setattr(pool, "health", lambda c: None)
    restarted = []
    monkeypatch.setattr(pool, "restart", lambda c, r: restarted.append((c, r)))
    summary = pool.cycle()
    assert summary["restarted"] == len(pool.CONTAINERS)
    assert all("unhealthy" in r for _, r in restarted)
    # телеметрия записана — датасет для минимодели
    events = [json.loads(l) for l in open(tmp_path / "tel.jsonl")]
    assert len(events) == len(pool.CONTAINERS)


def test_pool_cycle_rotates_on_schedule(monkeypatch, tmp_path) -> None:
    import scripts.camoufox_pool as pool

    monkeypatch.setattr(pool, "TELEMETRY", tmp_path / "tel.jsonl")
    monkeypatch.setattr(pool, "inspect",
                        lambda c: {"status": "running"})
    monkeypatch.setattr(pool, "health",
                        lambda c: {"uptime_s": 10**7, "requests_ok": 500,
                                   "requests_fail": 5, "fingerprint_seed": "x"})
    monkeypatch.setattr(pool, "mem_mb", lambda c: 200.0)
    rotated = []
    monkeypatch.setattr(pool, "rotate_seed", lambda c: "fp-new")
    monkeypatch.setattr(pool, "restart", lambda c, r: rotated.append((c, r)))
    summary = pool.cycle()
    assert summary["rotated"] == len(pool.CONTAINERS)
    assert all("мутация" in r for _, r in rotated)


def test_pool_cycle_mem_leak_restart(monkeypatch, tmp_path) -> None:
    import scripts.camoufox_pool as pool

    monkeypatch.setattr(pool, "TELEMETRY", tmp_path / "tel.jsonl")
    monkeypatch.setattr(pool, "inspect", lambda c: {"status": "running"})
    monkeypatch.setattr(pool, "health",
                        lambda c: {"uptime_s": 60, "requests_ok": 3})
    monkeypatch.setattr(pool, "mem_mb", lambda c: 900.0)
    restarted = []
    monkeypatch.setattr(pool, "restart", lambda c, r: restarted.append(r))
    assert pool.cycle()["restarted"] == len(pool.CONTAINERS)
    assert all("mem" in r for r in restarted)


# ---------- boterdrop adapter ----------

@pytest.fixture()
def boter(monkeypatch):
    monkeypatch.setenv("BOTERDROP_URL", "http://127.0.0.1:64503")
    from scraper_orchestration.captcha.boterdrop import BoterdropSolver

    return BoterdropSolver()


def _mock_responses(monkeypatch, seq):
    """seq — список ответов по очереди на любые GET."""
    import scraper_orchestration.captcha.boterdrop as bd
    it = iter(seq)
    monkeypatch.setattr(bd, "_get", lambda url, timeout=30: next(it))


@pytest.mark.asyncio
async def test_boterdrop_turnstile_flow(boter, monkeypatch) -> None:
    _mock_responses(monkeypatch, [
        {"task_id": "t1", "status": "accepted"},
        {"status": "process"},
        {"status": "success", "token": "XXXX.token"},
    ])
    import scraper_orchestration.captcha.boterdrop as bd

    monkeypatch.setattr(bd, "POLL_INTERVAL", 0.01)
    res = await boter.solve_token(CaptchaKind.TURNSTILE, "site-key-1",
                                  "https://example.com/page")
    assert res.ok and res.token == "XXXX.token" and res.solver == "boterdrop"


@pytest.mark.asyncio
async def test_boterdrop_clearance_returns_cookie(boter, monkeypatch) -> None:
    _mock_responses(monkeypatch, [
        {"task_id": "t2", "status": "accepted"},
        {"status": "success", "cf_clearance": "cf-abc",
         "user_agent": "Mozilla/5.0 ..."},
    ])
    import scraper_orchestration.captcha.boterdrop as bd

    monkeypatch.setattr(bd, "POLL_INTERVAL", 0.01)
    res = await boter.solve_clearance("https:// protected.example")
    assert res.ok and res.token == "cf-abc" and "UA" in res.detail


@pytest.mark.asyncio
async def test_boterdrop_hcaptcha_unsupported(boter) -> None:
    res = await boter.solve_token(CaptchaKind.HCAPTCHA, "k", "https://x.y")
    assert res.ok is False and "не поддерживается" in res.detail


def test_boterdrop_off_without_env(monkeypatch) -> None:
    monkeypatch.delenv("BOTERDROP_URL", raising=False)
    from scraper_orchestration.captcha.boterdrop import BoterdropSolver

    assert BoterdropSolver().available() is False


@pytest.mark.asyncio
async def test_router_tries_boterdrop_after_stealth(monkeypatch) -> None:
    import scraper_orchestration.captcha.base as base

    monkeypatch.setattr(base, "_turnstile", lambda: None)

    class FakeBoter:
        name = "boterdrop"

        def available(self):
            return True

        async def solve_image(self, b):
            return base.CaptchaSolution(ok=False)

        async def solve_token(self, kind, k, u):
            return base.CaptchaSolution(ok=True, token="bd-tok",
                                         solver=self.name)

    monkeypatch.setattr(base, "_boterdrop", lambda: FakeBoter())
    monkeypatch.setattr(base, "_remote", lambda: None)
    res = await solve(CaptchaKind.TURNSTILE, site_key="sk", page_url="https://a.b")
    assert res.ok and res.solver == "boterdrop"

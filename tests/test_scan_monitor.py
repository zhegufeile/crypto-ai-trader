from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from app.api.routes_diagnostics import router
from app.config import Settings
from app.core import scheduler
from app.core.scan_monitor import ScanMonitor
from app.core.signal_engine import SignalEngine
from app.data.schema import Candidate, MarketSnapshot


def sample(symbol="SCANUSDT"):
    return Candidate(snapshot=MarketSnapshot(
        symbol=symbol, price=100, price_change_pct_24h=6, quote_volume_24h=120_000_000,
        market_regime="trend_or_acceleration", follow_through_score=0.8,
    ), hard_score=70)


@pytest.mark.asyncio
async def test_scheduled_snapshot_uses_actual_decision_and_never_refetches(monkeypatch):
    calls = []

    class Collector:
        def __init__(self, settings):
            pass

        async def collect_candidates(self):
            calls.append(1)
            return [sample()]

    monkeypatch.setattr(scheduler, "MarketCollector", Collector)
    monitor = ScanMonitor(120)
    settings = Settings(
        _env_file=None, use_simulation=True, live_trading_enabled=False,
        signal_strategy_card_allowlist=["candidate_institutional_wyckoff_retest_long_v4"],
    )
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as db:
        result = await scheduler.run_scan_once(session=db, settings=settings, monitor=monitor)
        assert result["signals"] == 0
        await scheduler.run_scan_once(session=db, settings=settings, strategy_tier_mode="core-only")
    assert calls == [1, 1]
    assert monitor.summary()["rounds"] == monitor.summary()["candidates"] == 1
    assert monitor.diagnostics[0].rejection_reason.endswith("needs a confirmed channel break with volume")
    web = FastAPI()
    web.include_router(router)
    web.state.scan_monitor = monitor
    web.state.scheduler = SimpleNamespace(running=True)
    with TestClient(web) as client:
        assert "diagnostics" not in client.get("/diagnostics/scans").json()
        data = client.get("/diagnostics/scans?details=true").json()
    assert data["running"] and not data["stale"]
    assert data["diagnostics"][0]["symbol"] == "SCANUSDT"
    assert data["latest"]["rejections"] == {data["diagnostics"][0]["rejection_reason"]: 1}
    assert calls == [1, 1]


def test_scan_monitor_counts_errors_and_clears_obsolete_signals():
    monitor = ScanMonitor(120)
    assert monitor.summary()["latest"] is None
    monitor.history.append((datetime.now(UTC) - timedelta(hours=25), "ok", 500, 22))
    monitor.record({"candidates": 2, "signals": 1, "simulated_trades": 0}, [])
    assert monitor.summary()["latest"]["orders"] == 0
    monitor.record({"status": "busy"}, [])
    assert monitor.summary()["rounds"] == 1
    monitor.record({"candidates": 3, "circuit_breaker": True}, [])
    assert monitor.summary()["latest"]["status"] == "circuit_breaker"
    monitor.record({"status": "error", "error": "not-for-display"}, [])
    summary = monitor.summary()
    assert summary["rounds"] == 3 and summary["failed"] == 1
    assert summary["candidates"] == 5 and summary["signals"] == 1
    assert summary["latest"]["signals"] == 0 and "not-for-display" not in str(summary)
    assert not monitor.diagnostics
    monitor.latest["completed_at"] -= timedelta(minutes=6)
    assert monitor.summary()["stale"]


def test_read_cards_once_per_scan_then_reload(monkeypatch):
    engine = SignalEngine(Settings(_env_file=None))
    calls = []

    def load_cards():
        calls.append(1)
        return []

    monkeypatch.setattr(engine.strategy_store, "list_cards", load_cards)
    for _ in range(2):
        diagnostics = []
        engine.generate_signals([sample("AUSDT"), sample("BUSDT")], diagnostics_out=diagnostics)
        assert len(diagnostics) == 2
    assert len(calls) == 2

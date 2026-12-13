import httpx
import asyncio
import pytest
from fastapi.testclient import TestClient
from sqlmodel import SQLModel, Session, create_engine
from datetime import UTC, datetime, timedelta

from app.config import Settings
from app.core.live_trader import BinanceLiveTrader, BinanceLiveTradingError
from app.core.simulator import Simulator
from app.main import app
from app.storage.repositories import TradeRepository
from app.data.schema import TradeSignal


def build_signal():
    return TradeSignal(symbol="BTCUSDT", direction="long", structure="pullback",
                       entry=100, stop_loss=95, take_profit=110,
                       confidence=0.8, rr=2, score=80)


def test_write_timeout_does_not_retry_through_proxy(monkeypatch):
    calls = []
    class Client:
        def __init__(self, **kwargs):
            calls.append(kwargs)
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def request(self, *args, **kwargs):
            raise httpx.ReadTimeout("response lost")
    monkeypatch.setattr(httpx, "Client", Client)
    trader = BinanceLiveTrader(Settings(_env_file=None, binance_proxy_url="http://proxy:1234"))
    with pytest.raises(BinanceLiveTradingError) as caught:
        trader._request_with_fallback("POST", "/fapi/v1/order", {}, {})
    assert caught.value.context["execution_unknown"]
    assert len(calls) == 1


def test_auth_blocks_live_api_and_allows_authenticated_browser(monkeypatch):
    monkeypatch.setattr("app.core.api_security.get_settings", lambda: Settings(
        _env_file=None, env="prod", admin_api_token="test-only-secret",
    ))
    client = TestClient(app)
    assert client.get("/").status_code == 401
    assert client.post("/admin/scan").status_code == 401
    assert client.get("/", auth=("admin", "test-only-secret")).status_code == 200


def test_live_reset_is_rejected_before_touching_database(monkeypatch):
    monkeypatch.setattr("app.core.api_security.get_settings", lambda: Settings(_env_file=None))
    monkeypatch.setattr("app.api.routes_positions.get_settings", lambda: Settings(_env_file=None, use_simulation=False))
    assert TestClient(app).post("/positions/reset").status_code == 409


def test_failed_close_leaves_protection_orders_intact(monkeypatch):
    trader = BinanceLiveTrader(Settings(_env_file=None))
    monkeypatch.setattr(trader, "_get_position_risk", lambda s: {"positionAmt": "1"})
    monkeypatch.setattr(trader, "_get_symbol_rules", lambda s: {"step_size": 0.001})
    def fail(*args, **kwargs):
        raise BinanceLiveTradingError("close rejected")
    monkeypatch.setattr(trader, "_signed_request", fail)
    monkeypatch.setattr(trader, "_cancel_protection_orders", lambda s: pytest.fail("stop cancelled before confirmed close"))
    with pytest.raises(BinanceLiveTradingError):
        trader._reduce_only_close("BTCUSDT", "long", 1)


def test_unknown_entry_is_not_resubmitted(monkeypatch):
    trader = BinanceLiveTrader(Settings(_env_file=None))
    trade = Simulator(Settings(_env_file=None)).open_trade(build_signal(), 200)
    trade.status = "entry_in_progress"
    trade.exit_reason = "entry outcome unknown; reconcile before retrying"
    monkeypatch.setattr(trader, "_get_position_risk", lambda s: {"positionAmt": "0"})
    monkeypatch.setattr(trader, "_enter_live_position", lambda t: pytest.fail("duplicate entry"))
    from app.data.schema import MarketSnapshot
    with pytest.raises(BinanceLiveTradingError):
        trader._update_pending_trade(trade, MarketSnapshot(symbol=trade.symbol, price=trade.entry))
    assert trade.is_active


@pytest.mark.parametrize("response_unknown", [True, False])
def test_entry_failures_preserve_unresolved_exchange_exposure(monkeypatch, response_unknown):
    trader = BinanceLiveTrader(Settings(_env_file=None, use_simulation=False, live_order_check_seconds=0))
    trade = Simulator(Settings(_env_file=None)).open_trade(build_signal(), 200)
    for name in ("_assert_live_ready", "_assert_symbol_allowed", "_assert_no_existing_exchange_position", "_configure_symbol", "_assert_account_capacity"):
        monkeypatch.setattr(trader, name, lambda *args: None)
    monkeypatch.setattr(trader, "_get_mark_price", lambda s: 100)
    monkeypatch.setattr(trader, "_get_symbol_rules", lambda s: {})
    monkeypatch.setattr(trader, "_calculate_quantity", lambda *a: "2")
    monkeypatch.setattr(trader, "_get_position_risk", lambda s: {"positionAmt": "2", "entryPrice": "100", "markPrice": "100"})
    def request(*args, **kwargs):
        if response_unknown:
            raise BinanceLiveTradingError("timeout", context={"execution_unknown": True})
        return {"status": "FILLED"}
    def fail(*args):
        raise BinanceLiveTradingError("exchange unavailable")
    monkeypatch.setattr(trader, "_signed_request", request)
    monkeypatch.setattr(trader, "_ensure_exchange_protection", fail)
    monkeypatch.setattr(trader, "_reduce_only_close", fail)
    with pytest.raises(BinanceLiveTradingError) as caught:
        trader._enter_live_position(trade)
    assert caught.value.trade is trade
    assert trade.status == ("entry_in_progress" if response_unknown else "open")
    assert trade.remaining_notional_usdt == 200
    assert trade.closed_at is None


def test_configuration_failure_is_not_silently_accepted(monkeypatch):
    trader = BinanceLiveTrader(Settings(_env_file=None))
    monkeypatch.setattr(trader, "_sync_server_time", lambda **kwargs: None)
    def fail(*args):
        raise BinanceLiveTradingError('binance http 400: {"code":-4000,"msg":"invalid leverage"}')
    monkeypatch.setattr(trader, "_request_with_fallback", fail)
    with pytest.raises(BinanceLiveTradingError):
        trader._signed_request("POST", "/fapi/v1/leverage", {}, tolerate_errors=True)


def test_daily_pnl_query_excludes_previous_day_and_cancelled():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    now = datetime.now(UTC)
    with Session(engine) as session:
        for status, age, pnl, fee in [("closed", 0, -60, 1), ("closed", 2, 100, 1), ("cancelled", 0, 20, 0)]:
            trade = Simulator(Settings(_env_file=None)).open_trade(build_signal(), 200)
            trade.status, trade.realized_pnl_usdt, trade.fees_paid_usdt = status, pnl, fee
            trade.closed_at = now - timedelta(days=age)
            TradeRepository(session).save_trade(trade)
        assert TradeRepository(session).realized_pnl_since(now - timedelta(hours=1)) == -61


@pytest.mark.asyncio
async def test_manual_and_scheduled_scan_cannot_overlap(monkeypatch):
    from app.core import scheduler
    started, release = asyncio.Event(), asyncio.Event()
    async def scan(*args):
        started.set()
        await release.wait()
        return {"status": "ok"}
    monkeypatch.setattr(scheduler, "_run_scan_once", scan)
    task = asyncio.create_task(scheduler.run_scan_once())
    try:
        await started.wait()
        assert (await scheduler.run_scan_once())["status"] == "busy"
    finally:
        release.set()
        assert (await task)["status"] == "ok"

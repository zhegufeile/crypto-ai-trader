from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from app.api.routes_account import _wilson_lower_bound
from app.core.simulator import SimulatedTrade
from app.config import Settings
from app.main import app


class FakeTradeRepo:
    def __init__(self, session):
        self.session = session

    def list_all_trades(self, limit: int = 1000):
        now = datetime.now(UTC)
        return [
            SimulatedTrade(
                id="open-1",
                symbol="BTCUSDT",
                direction="long",
                structure="breakout",
                entry=100,
                stop_loss=95,
                take_profit=112,
                notional_usdt=100,
                remaining_notional_usdt=80,
                initial_stop_loss=95,
                current_stop_loss=98,
                tp1_price=105,
                tp2_price=110,
                status="open",
                unrealized_pnl_usdt=12,
                realized_pnl_usdt=4,
                pnl_usdt=16,
                opened_at=now,
                updated_at=now,
                primary_strategy_name="derrrrrrq_generic",
                matched_strategy_names=["derrrrrrq_generic", "onchainos_smart_money_gate"],
            ),
            SimulatedTrade(
                id="closed-1",
                symbol="ETHUSDT",
                direction="short",
                structure="pullback",
                entry=50,
                stop_loss=52,
                take_profit=44,
                notional_usdt=100,
                remaining_notional_usdt=0,
                initial_stop_loss=52,
                current_stop_loss=52,
                tp1_price=48,
                tp2_price=46,
                status="closed",
                realized_pnl_usdt=25,
                pnl_usdt=25,
                opened_at=now - timedelta(hours=6),
                updated_at=now - timedelta(hours=1),
                closed_at=now - timedelta(hours=1),
                primary_strategy_name="derrrrrrq_generic",
                matched_strategy_names=["derrrrrrq_generic"],
            ),
        ]


class FakeFeeRepo:
    def __init__(self, session):
        self.session = session

    def sum_all(self):
        return 3.25

    def sum_since(self, cutoff):
        return 1.1


def test_card_trial_and_account_agree_on_net_wins_and_exclude_cancellations(monkeypatch):
    from app.api.routes_strategy_cards import _build_trade_metrics

    _, trade = FakeTradeRepo(None).list_all_trades()
    trade.realized_pnl_usdt = 0.05
    trade.fees_paid_usdt = 0.08
    cancelled = trade.model_copy(update={"status": "cancelled", "fees_paid_usdt": 0.0})
    trades = [trade, cancelled]
    monkeypatch.setattr(FakeTradeRepo, "list_all_trades", lambda self, limit=None: trades)
    monkeypatch.setattr("app.api.routes_account.TradeRepository", FakeTradeRepo)
    monkeypatch.setattr("app.api.routes_account.TradeFeeRepository", FakeFeeRepo)
    monkeypatch.setattr("app.api.routes_account.get_settings", lambda: Settings(
        _env_file=None, signal_strategy_card_allowlist=[trade.primary_strategy_name],
    ))
    payload = TestClient(app).get("/account/summary").json()
    metrics = _build_trade_metrics(trades)[trade.primary_strategy_name]
    assert metrics["sample_size"] == 1
    assert payload["win_rate"] == 0
    for row in (metrics, payload["strategy_attribution"][0], payload["strategy_trial"],
                payload["strategy_trial"]["per_strategy"][0]):
        assert (row["wins"], row["losses"], row["win_rate"]) == (0, 1, 0)
    assert payload["strategy_trial"]["net_realized_pnl_after_fees_usdt"] == -0.03


class FakeLiveTrader:
    def __init__(self, settings=None):
        self.settings = settings

    def _signed_request(self, method, path, params):
        return {
            "totalWalletBalance": "212.2832",
            "availableBalance": "92.1970",
            "totalUnrealizedProfit": "1.4321",
            "positions": [
                {"symbol": "BTCUSDT", "positionAmt": "0.01"},
                {"symbol": "ETHUSDT", "positionAmt": "0"},
            ],
        }


def test_cancelled_entry_does_not_reduce_account_or_strategy_win_rate(monkeypatch):
    class WithCancelled(FakeTradeRepo):
        def list_all_trades(self, limit=None):
            trades = super().list_all_trades(limit)
            cancelled = trades[1].model_copy(deep=True)
            cancelled.id = "cancelled-1"
            cancelled.status = "cancelled"
            cancelled.realized_pnl_usdt = 0
            trades.append(cancelled)
            return trades

    monkeypatch.setattr("app.api.routes_account.TradeRepository", WithCancelled)
    monkeypatch.setattr("app.api.routes_account.TradeFeeRepository", FakeFeeRepo)
    monkeypatch.setattr("app.api.routes_account.get_settings", lambda: Settings(use_simulation=True))
    payload = TestClient(app).get("/account/summary").json()
    assert payload["closed_trades"] == 1
    assert payload["cancelled_trades"] == 1
    assert payload["win_rate"] == 1.0
    assert payload["strategy_attribution"][0]["win_rate"] == 1.0


def test_account_summary_api_returns_simulation_metrics(monkeypatch):
    monkeypatch.setattr("app.api.routes_account.TradeRepository", FakeTradeRepo)
    monkeypatch.setattr("app.api.routes_account.TradeFeeRepository", FakeFeeRepo)
    monkeypatch.setattr("app.api.routes_account.get_settings", lambda: Settings(use_simulation=True))

    client = TestClient(app)
    response = client.get("/account/summary")

    assert response.status_code == 200
    payload = response.json()
    assert payload["mode"] == "simulation"
    assert payload["equity_usdt"] == payload["starting_balance_usdt"] + 41 - 3.25
    assert payload["net_pnl_usdt"] == 37.75
    assert payload["total_fees_usdt"] == 3.25
    assert payload["fees_24h_usdt"] == 1.1
    assert payload["open_positions"] == 1
    assert payload["closed_trades"] == 1
    assert payload["equity_curve"]
    assert payload["strategy_attribution"][0]["strategy_name"] == "derrrrrrq_generic"
    assert payload["strategy_attribution"][0]["total_pnl_usdt"] == 41.0
    assert payload["strategy_attribution"][0]["open_trades"] == 1
    assert payload["strategy_attribution"][0]["closed_trades"] == 1


def test_account_summary_api_returns_live_exchange_balances(monkeypatch):
    monkeypatch.setattr("app.api.routes_account.TradeRepository", FakeTradeRepo)
    monkeypatch.setattr("app.api.routes_account.TradeFeeRepository", FakeFeeRepo)
    monkeypatch.setattr("app.api.routes_account.BinanceLiveTrader", FakeLiveTrader)
    monkeypatch.setattr("app.api.routes_account.get_settings", lambda: Settings(use_simulation=False, live_trading_enabled=True))

    client = TestClient(app)
    response = client.get("/account/summary")

    assert response.status_code == 200
    payload = response.json()
    assert payload["mode"] == "live"
    assert payload["equity_usdt"] == 212.2832
    assert payload["available_balance_usdt"] == 92.197
    assert payload["unrealized_pnl_usdt"] == 1.4321
    assert payload["open_positions"] == 1
    assert payload["exchange_account_warning"] is None
    assert payload["strategy_attribution"][0]["strategy_name"] == "derrrrrrq_generic"


def test_account_summary_counts_live_open_positions_from_local_trade_rows(monkeypatch):
    class MultiLocalTradeRepo(FakeTradeRepo):
        def list_all_trades(self, limit: int = 1000):
            trades = super().list_all_trades(limit=limit)
            trades.insert(
                1,
                trades[0].model_copy(update={"id": "open-2", "symbol": "BTCUSDT", "remaining_notional_usdt": 70}),
            )
            return trades

    monkeypatch.setattr("app.api.routes_account.TradeRepository", MultiLocalTradeRepo)
    monkeypatch.setattr("app.api.routes_account.TradeFeeRepository", FakeFeeRepo)
    monkeypatch.setattr("app.api.routes_account.BinanceLiveTrader", FakeLiveTrader)
    monkeypatch.setattr("app.api.routes_account.get_settings", lambda: Settings(use_simulation=False, live_trading_enabled=True))

    client = TestClient(app)
    response = client.get("/account/summary")

    assert response.status_code == 200
    payload = response.json()
    assert payload["open_positions"] == 2


def test_account_summary_uses_matched_strategy_as_fallback_when_primary_is_missing(monkeypatch):
    class FallbackTradeRepo(FakeTradeRepo):
        def list_all_trades(self, limit: int = 1000):
            trades = super().list_all_trades(limit=limit)
            trades[0].primary_strategy_name = None
            trades[0].matched_strategy_names = ["onchainos_smart_money_gate", "derrrrrrq_generic"]
            return trades

    monkeypatch.setattr("app.api.routes_account.TradeRepository", FallbackTradeRepo)
    monkeypatch.setattr("app.api.routes_account.TradeFeeRepository", FakeFeeRepo)
    monkeypatch.setattr("app.api.routes_account.get_settings", lambda: Settings(use_simulation=True))

    client = TestClient(app)
    response = client.get("/account/summary")

    assert response.status_code == 200
    payload = response.json()
    assert any(item["strategy_name"] == "onchainos_smart_money_gate" for item in payload["strategy_attribution"])


def test_account_summary_reports_isolated_strategy_trial_readiness(monkeypatch):
    monkeypatch.setattr("app.api.routes_account.TradeRepository", FakeTradeRepo)
    monkeypatch.setattr("app.api.routes_account.TradeFeeRepository", FakeFeeRepo)
    monkeypatch.setattr(
        "app.api.routes_account.get_settings",
        lambda: Settings(
            use_simulation=True,
            signal_strategy_card_allowlist=["derrrrrrq_generic"],
            strategy_trial_target_win_rate=0.75,
            strategy_trial_min_closed_trades=1,
            strategy_trial_require_confidence_bound=False,
        ),
    )

    client = TestClient(app)
    response = client.get("/account/summary")

    assert response.status_code == 200
    trial = response.json()["strategy_trial"]
    assert trial["strategy_names"] == ["derrrrrrq_generic"]
    assert trial["closed_trades"] == 1
    assert trial["wins"] == 1
    assert trial["win_rate"] == 1.0
    assert trial["per_strategy"][0]["strategy_name"] == "derrrrrrq_generic"
    assert trial["per_strategy"][0]["ready_for_live_review"] is True
    assert trial["ready_for_live_review"] is True

def test_account_summary_requires_every_allowed_strategy_to_meet_trial_gate(monkeypatch):
    monkeypatch.setattr("app.api.routes_account.TradeRepository", FakeTradeRepo)
    monkeypatch.setattr("app.api.routes_account.TradeFeeRepository", FakeFeeRepo)
    monkeypatch.setattr(
        "app.api.routes_account.get_settings",
        lambda: Settings(
            use_simulation=True,
            signal_strategy_card_allowlist=["derrrrrrq_generic", "missing_candidate"],
            strategy_trial_target_win_rate=0.75,
            strategy_trial_min_closed_trades=1,
            strategy_trial_require_confidence_bound=False,
        ),
    )

    client = TestClient(app)
    response = client.get("/account/summary")

    assert response.status_code == 200
    trial = response.json()["strategy_trial"]
    per_strategy = {item["strategy_name"]: item for item in trial["per_strategy"]}
    assert per_strategy["derrrrrrq_generic"]["ready_for_live_review"] is True
    assert per_strategy["missing_candidate"]["closed_trades"] == 0
    assert per_strategy["missing_candidate"]["ready_for_live_review"] is False
    assert trial["sample_target_met"] is False
    assert trial["win_rate_target_met"] is False
    assert trial["ready_for_live_review"] is False

def test_strategy_trial_confidence_floor_accepts_70_wins_out_of_100():
    assert _wilson_lower_bound(69, 100, 1.96) < 0.60
    assert _wilson_lower_bound(70, 100, 1.96) >= 0.60

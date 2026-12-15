from pathlib import Path

import pytest

from app.api.routes_strategy_cards import _build_trade_metrics
from app.config import Settings
from app.core.signal_engine import SignalEngine
from app.core.simulator import Simulator
from app.data.market_collector import MarketCollector
from app.data.schema import MarketSnapshot


def _bar(close, volume):
    return [0, close, close + 0.5, close - 0.5, close, volume]


def test_tencent_template_matches_v4_simulation_rules():
    project = Path(__file__).resolve().parents[1]
    local = Settings(_env_file=project / ".env.prod.sim.example")
    cloud = Settings(_env_file=project / ".env.tencent.prod.example")
    assert cloud.use_simulation and not cloud.live_trading_enabled and not cloud.live_force_immediate_entry_for_testing
    assert cloud.scan_interval_seconds == 120 and cloud.max_candidates == 60
    assert cloud.candidate_buffer_multiplier == 1
    assert not cloud.onchain_signal_snapshot_file and cloud.onchain_risk_snapshot_file
    for key in (
        "signal_strategy_card_allowlist", "signal_strategy_tier_mode", "require_strategy_card_match",
        "min_breakout_acceptance_score", "min_relative_volume_ratio", "min_rr", "confidence_threshold",
        "simulation_loss_cooldown_minutes", "max_consecutive_losses", "daily_max_loss_usdt",
        "max_open_positions", "max_same_direction_positions", "max_position_notional_usdt",
        "simulation_starting_balance_usdt", "strategy_trial_target_win_rate", "strategy_trial_preferred_win_rate",
    ):
        assert getattr(cloud, key) == getattr(local, key), key


@pytest.mark.parametrize("side, direction", [(1, "long"), (-1, "short")])
@pytest.mark.parametrize("move", [3, 5])
def test_v4_channel_retest_to_net_close(side, direction, move):
    template = Path(__file__).resolve().parents[1] / ".env.prod.sim.example"
    settings = Settings(_env_file=template, use_simulation=True, live_trading_enabled=False)
    card = f"candidate_institutional_wyckoff_retest_{direction}_v4"
    assert card in settings.signal_strategy_card_allowlist
    engine = SignalEngine(settings)
    collector = MarketCollector(settings)
    price = 100 + side * 0.55
    bars = [_bar(100, 10) for _ in range(21)] + [_bar(100 + side * 0.8, 18), _bar(price, 6)]
    trend = [_bar(100 + side * i * 0.1, 10) for i in range(60)]
    context = collector._derive_execution_context(price, side * move, bars, trend, trend)
    snapshot = MarketSnapshot(
        symbol="TESTUSDT", price=price, price_change_pct_24h=side * move,
        quote_volume_24h=200_000_000, btc_trend="flat", funding_rate=0, oi=500,
        market_regime=collector._market_regime(side * move, "flat", 1, 200_000_000),
        cross_sectional_momentum_percentile=0.5 + side * 0.4,
        btc_relative_return_pct=side * 4, market_breadth_score=0.5 + side * 0.2,
        follow_through_score=0.8, retest_quality_score=0.7,
        relative_strength_score=0.5 + side * 0.3, relative_weakness_score=0.5 - side * 0.3,
        **context,
    )
    candidate = collector._score_snapshot(snapshot)
    (signal,) = engine.generate_signals([candidate], strategy_tier_mode=settings.signal_strategy_tier_mode)
    assert signal.primary_strategy_name == card
    assert signal.direction.value == direction
    assert signal.structure.value == "breakout"
    assert signal.score < 100
    assert snapshot.relative_volume_ratio < 1

    simulator = Simulator(settings)
    trade = simulator.open_trade(signal, 800)
    assert trade.status == "pending_entry"
    next_price = price + side * 0.05
    bars.append(_bar(next_price, 8))
    refreshed = collector._derive_execution_context(next_price, side * move, bars, trend, trend)
    simulator.update_trade(trade, snapshot.model_copy(update={"price": next_price, **refreshed}))
    assert trade.status == "open"
    assert trade.entry == next_price
    assert trade.unrealized_pnl_usdt == 0
    simulator.update_trade(trade, snapshot.model_copy(update={"price": trade.tp1_price + side * 0.1}))
    assert trade.tp1_hit and trade.remaining_notional_usdt == 800
    retraced = trade.tp1_price - side * 0.3
    simulator.update_trade(trade, snapshot.model_copy(update={"price": retraced}))
    assert trade.status == "closed"
    assert trade.realized_pnl_usdt == pytest.approx(side * (retraced / next_price - 1) * 800)
    assert trade.net_realized_pnl_usdt > 0
    assert _build_trade_metrics([trade])[card]["wins"] == 1

    settings.live_force_immediate_entry_for_testing = True
    assert not engine.generate_signals([candidate])
    settings.live_force_immediate_entry_for_testing = False
    settings.live_trading_enabled = True
    assert not engine.generate_signals([candidate])
    settings.use_simulation = False
    assert not engine.generate_signals([candidate])
    settings.use_simulation = True
    settings.live_trading_enabled = False
    snapshot.breakout_volume_ratio = None
    snapshot.relative_volume_ratio = 2.0
    assert not engine.generate_signals([candidate])

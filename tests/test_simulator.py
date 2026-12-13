import pytest

from app.core.simulator import Simulator
from app.config import Settings
from app.data.schema import Direction, MarketSnapshot, StructureType, TradeSignal


def build_signal() -> TradeSignal:
    return TradeSignal(
        symbol="BTCUSDT",
        direction=Direction.LONG,
        confidence=0.8,
        rr=2.5,
        score=88,
        entry=100,
        stop_loss=95,
        take_profit=112,
        structure=StructureType.BREAKOUT,
        management_plan=[
            "do not widen the initial stop once the trade is live",
            "if expansion fails to continue soon after entry, exit instead of hoping for delayed follow-through",
        ],
    )


def test_simulator_opens_trade_with_confirmation_for_breakout():
    trade = Simulator(settings=Settings(live_force_immediate_entry_for_testing=False)).open_trade(build_signal(), 50)

    assert trade.symbol == "BTCUSDT"
    assert trade.notional_usdt == 50
    assert trade.status == "pending_entry"
    assert trade.entry_confirmed is False
    assert trade.current_stop_loss == 95


def test_simulator_can_force_immediate_entry_for_local_live_testing():
    settings = Settings(use_simulation=True, live_force_immediate_entry_for_testing=True)
    trade = Simulator(settings=settings).open_trade(build_signal(), 50)

    assert trade.status == "open"
    assert trade.entry_mode == "market"
    assert trade.entry_confirmed is True
    assert trade.fees_paid_usdt == 50 * settings.simulation_fee_rate


def test_simulator_confirms_breakout_then_arms_tp1_profit_lock():
    simulator = Simulator(settings=Settings(live_force_immediate_entry_for_testing=False))
    trade = simulator.open_trade(build_signal(), 100)

    confirmed = simulator.update_trade(
        trade,
        MarketSnapshot(
            symbol="BTCUSDT",
            price=100.4,
            breakout_acceptance_score=0.75,
            relative_volume_ratio=1.4,
            quote_volume_24h=100_000_000,
            price_change_pct_24h=5,
            btc_trend="up",
            follow_through_score=0.6,
            retest_quality_score=0.6,
        ),
    )
    assert confirmed.status == "open"
    assert confirmed.entry_confirmed is True
    assert confirmed.entry == 100.4
    assert confirmed.quantity == confirmed.remaining_quantity == round(100 / 100.4, 8)
    assert confirmed.unrealized_pnl_usdt == 0
    assert confirmed.min_price_seen == confirmed.max_price_seen == 100.4

    locked = simulator.update_trade(
        confirmed,
        MarketSnapshot(
            symbol="BTCUSDT",
            price=105.2,
            quote_volume_24h=100_000_000,
            price_change_pct_24h=6,
            btc_trend="up",
            follow_through_score=0.7,
            retest_quality_score=0.65,
        ),
    )
    assert locked.tp1_hit is True
    assert locked.status == "open"
    assert locked.remaining_notional_usdt == locked.notional_usdt
    assert locked.current_stop_loss == locked.tp1_price


def test_simulator_closes_when_price_retraces_back_to_tp1_lock():
    simulator = Simulator(settings=Settings(live_force_immediate_entry_for_testing=False))
    trade = simulator.open_trade(build_signal(), 100)
    trade.status = "open"
    trade.entry_confirmed = True

    armed = simulator.update_trade(
        trade,
        MarketSnapshot(
            symbol="BTCUSDT",
            price=105.2,
            quote_volume_24h=100_000_000,
            price_change_pct_24h=6,
            btc_trend="up",
            follow_through_score=0.7,
            retest_quality_score=0.65,
        ),
    )
    closed = simulator.update_trade(
        armed,
        MarketSnapshot(
            symbol="BTCUSDT",
            price=105.0,
            quote_volume_24h=100_000_000,
            price_change_pct_24h=5.5,
            btc_trend="up",
            follow_through_score=0.55,
            retest_quality_score=0.6,
        ),
    )

    assert closed.status == "closed"
    assert closed.exit_reason == "take profit lock retraced at tp1"
    assert closed.remaining_notional_usdt == 0


def test_simulator_arms_tp3_and_closes_on_retrace_to_tp3():
    simulator = Simulator(settings=Settings(live_force_immediate_entry_for_testing=False))
    trade = simulator.open_trade(build_signal(), 100)
    trade.status = "open"
    trade.entry_confirmed = True

    armed_tp1 = simulator.update_trade(
        trade,
        MarketSnapshot(
            symbol="BTCUSDT",
            price=105.2,
            quote_volume_24h=100_000_000,
            price_change_pct_24h=6,
            btc_trend="up",
            follow_through_score=0.7,
            retest_quality_score=0.65,
        ),
    )
    armed_tp2 = simulator.update_trade(
        armed_tp1,
        MarketSnapshot(
            symbol="BTCUSDT",
            price=110.3,
            quote_volume_24h=100_000_000,
            price_change_pct_24h=9,
            btc_trend="up",
            follow_through_score=0.8,
            retest_quality_score=0.7,
        ),
    )
    armed_tp3 = simulator.update_trade(
        armed_tp2,
        MarketSnapshot(
            symbol="BTCUSDT",
            price=112.3,
            quote_volume_24h=100_000_000,
            price_change_pct_24h=11,
            btc_trend="up",
            follow_through_score=0.85,
            retest_quality_score=0.72,
        ),
    )

    assert armed_tp3.trail_active is True
    assert armed_tp3.current_stop_loss == armed_tp3.take_profit

    closed = simulator.update_trade(
        armed_tp3,
        MarketSnapshot(
            symbol="BTCUSDT",
            price=112.0,
            quote_volume_24h=100_000_000,
            price_change_pct_24h=10.2,
            btc_trend="up",
            follow_through_score=0.75,
            retest_quality_score=0.68,
        ),
    )

    assert closed.status == "closed"
    assert closed.exit_reason == "take profit lock retraced at tp3"


@pytest.mark.parametrize("side,exit_price", [(Direction.LONG, 93), (Direction.SHORT, 107)])
def test_simulated_stop_gap_uses_observed_price_and_exit_notional(side, exit_price):
    signal = build_signal()
    if side == Direction.SHORT:
        signal = signal.model_copy(update={"direction": side, "stop_loss": 105, "take_profit": 88})
    simulator = Simulator(Settings(_env_file=None, live_force_immediate_entry_for_testing=True))
    trade = simulator.open_trade(signal, 100)
    simulator.update_trade(trade, MarketSnapshot(symbol=signal.symbol, price=exit_price))
    assert trade.status == "closed"
    assert trade.realized_pnl_usdt == -7
    assert trade.fees_paid_usdt == pytest.approx((100 + exit_price) * simulator.settings.simulation_fee_rate)


def test_pending_cannot_fill_on_fallback_failed_breakout_or_after_tp1():
    simulator = Simulator(Settings(_env_file=None))
    trade = simulator.open_trade(build_signal(), 100)
    simulator.update_trade(trade, MarketSnapshot(symbol=trade.symbol, price=100, source="live_trade_fallback"))
    assert trade.status == "pending_entry"
    simulator.update_trade(trade, MarketSnapshot(symbol=trade.symbol, price=100))
    assert trade.status == "pending_entry"
    simulator.update_trade(trade, MarketSnapshot(symbol=trade.symbol, price=101, breakout_acceptance_score=0))
    assert trade.status != "open"
    trade = simulator.open_trade(build_signal(), 100)
    simulator.update_trade(trade, MarketSnapshot(symbol=trade.symbol, price=105, breakout_acceptance_score=0.8))
    assert trade.status == "cancelled"
    assert trade.fees_paid_usdt == 0


@pytest.mark.parametrize("side", [1, -1])
def test_pending_cancels_if_confirmation_price_no_longer_meets_min_rr(side):
    simulator = Simulator(Settings(_env_file=None, min_rr=2))
    signal = build_signal()
    if side < 0:
        signal = signal.model_copy(update={"direction": Direction.SHORT, "stop_loss": 105, "take_profit": 88})
    trade = simulator.open_trade(signal, 100)
    snapshot = MarketSnapshot(
        symbol=trade.symbol, price=100 + side, price_change_pct_24h=side * 5,
        breakout_acceptance_score=0.8, breakout_volume_ratio=1.5, follow_through_score=0.7,
    )
    simulator.update_trade(trade, snapshot)
    assert trade.status == "cancelled"
    assert "reward/risk" in trade.exit_reason
    assert not trade.entry_confirmed
    assert trade.remaining_notional_usdt == trade.remaining_quantity == trade.remaining_size_pct == 0
    assert trade.fees_paid_usdt == 0


def test_simulator_trails_above_target_with_atr_after_price_runs():
    simulator = Simulator(settings=Settings(live_force_immediate_entry_for_testing=False, target_trailing_atr_multiplier=1.5))
    trade = simulator.open_trade(build_signal(), 100)
    trade.status = "open"
    trade.entry_confirmed = True

    running = simulator.update_trade(
        trade,
        MarketSnapshot(
            symbol="BTCUSDT",
            price=120,
            atr=2,
            quote_volume_24h=100_000_000,
            price_change_pct_24h=13,
            btc_trend="up",
            follow_through_score=0.85,
            retest_quality_score=0.72,
        ),
    )

    assert running.trail_active is True
    assert running.current_stop_loss == 117

    still_open = simulator.update_trade(
        running,
        MarketSnapshot(
            symbol="BTCUSDT",
            price=117.5,
            atr=2,
            quote_volume_24h=100_000_000,
            price_change_pct_24h=11,
            btc_trend="up",
            follow_through_score=0.7,
            retest_quality_score=0.68,
        ),
    )
    assert still_open.status == "open"

    closed = simulator.update_trade(
        still_open,
        MarketSnapshot(
            symbol="BTCUSDT",
            price=116.9,
            atr=2,
            quote_volume_24h=100_000_000,
            price_change_pct_24h=10,
            btc_trend="up",
            follow_through_score=0.65,
            retest_quality_score=0.62,
        ),
    )

    assert closed.status == "closed"
    assert closed.exit_reason == "take profit lock retraced at tp3"


def test_simulator_exits_when_security_risk_flips_critical():
    simulator = Simulator(settings=Settings(live_force_immediate_entry_for_testing=False))
    trade = simulator.open_trade(build_signal(), 100)
    trade.status = "open"
    trade.entry_confirmed = True

    closed = simulator.update_trade(
        trade,
        MarketSnapshot(
            symbol="BTCUSDT",
            price=101,
            quote_volume_24h=100_000_000,
            price_change_pct_24h=5,
            btc_trend="up",
            onchain_honeypot=True,
            onchain_is_safe_buy=False,
            onchain_risk_level="CRITICAL",
        ),
    )

    assert closed.status == "closed"
    assert closed.exit_reason == "security risk invalidated the trade"


@pytest.mark.parametrize("source", ["binance", "live_trade_fallback"])
def test_simulator_cancels_pending_trade_after_timeout(source):
    simulator = Simulator(settings=Settings(live_force_immediate_entry_for_testing=False))
    trade = simulator.open_trade(build_signal(), 100)
    trade.opened_at = trade.opened_at.replace(year=trade.opened_at.year - 1)

    cancelled = simulator.update_trade(
        trade,
        MarketSnapshot(
            symbol="BTCUSDT",
            price=100.1,
            source=source,
            quote_volume_24h=100_000_000,
            price_change_pct_24h=5,
            btc_trend="up",
            follow_through_score=0.3,
            retest_quality_score=0.3,
        ),
    )

    assert cancelled.status == "cancelled"
    assert cancelled.exit_reason == "entry confirmation timed out"

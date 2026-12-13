from datetime import UTC, datetime, timedelta

import pytest

from app.config import Settings
from app.data.market_collector import MarketCollector


def _kline(close: float, volume: float, close_time: datetime | None = None) -> list:
    row = [0, close - 0.5, close + 1.0, close - 1.0, close, volume]
    if close_time is not None:
        row.append(int(close_time.timestamp() * 1000))
    return row


def _binance_kline(
    *,
    open_price: float,
    high: float,
    low: float,
    close: float,
    volume: float,
    taker_buy_volume: float,
) -> list:
    return [
        0,
        open_price,
        high,
        low,
        close,
        volume,
        0,
        0,
        0,
        taker_buy_volume,
    ]


def test_completed_klines_excludes_the_current_open_candle():
    now = datetime.now(UTC)
    candles = [
        _kline(100, 10, now - timedelta(minutes=5)),
        _kline(101, 999, now + timedelta(minutes=5)),
    ]

    completed = MarketCollector._completed_klines(candles)

    assert len(completed) == 1
    assert completed[0][4] == 100


def test_execution_context_ignores_open_candle_volume():
    now = datetime.now(UTC)
    closed = [
        _kline(100 + index * 0.1, 10, now - timedelta(minutes=30 - index))
        for index in range(6)
    ]
    open_candle = _kline(101, 1_000, now + timedelta(minutes=5))

    context = MarketCollector._derive_execution_context(
        price=101,
        price_change_pct=5,
        klines_5m=closed + [open_candle],
        klines_1h=[],
        klines_4h=[],
    )

    assert context["relative_volume_ratio"] == 1.0


def test_completed_klines_keeps_legacy_rows_without_close_timestamp():
    candle = _kline(100, 10)

    assert MarketCollector._completed_klines([candle]) == [candle]


@pytest.mark.parametrize("side", [1, -1])
def test_channel_excludes_confirmation_window_and_preserves_breakout_volume(side):
    level = 100 + side
    history = [_kline(100, 10) for _ in range(20)]
    recent = [_kline(level + side * move, volume) for move, volume in [(0.4, 18), (0.2, 9), (0.05, 6)]]
    bars = history + recent
    assert MarketCollector._breakout_level(bars, side * 5) == level
    context = MarketCollector._derive_execution_context(level + side * 0.05, side * 5, bars, [], [])
    assert context["breakout_acceptance_score"] >= 0.55
    assert context["breakout_volume_ratio"] == 1.8
    assert context["relative_volume_ratio"] < 1


@pytest.mark.parametrize("side", [1, -1])
def test_unconfirmed_or_failed_breakout_cannot_pass_even_at_low_thresholds(side):
    level = 100 + side
    history = [_kline(100, 10) for _ in range(20)]
    held = _kline(level + 0.2 * side, 20)
    touch = _kline(level, 20)
    failed = _kline(100, 25)
    cases = [
        (history + [touch] * 3, level),
        (history + [held, held, failed], level),
        (history + [held] * 3, 100),
        (history[:-1] + [held] * 3, level),
        (history + [touch, touch, _kline(level + side, 50, datetime.now(UTC) + timedelta(minutes=1))], level),
    ]
    for bars, price in cases:
        context = MarketCollector._derive_execution_context(price, side * 5, bars, [], [])
        assert context["breakout_acceptance_score"] == 0


def test_weak_breakout_volume_cannot_borrow_a_spike_inside_channel():
    bars = [_kline(100, 10) for _ in range(20)] + [_kline(100, 100), _kline(100, 10), _kline(101.2, 4)]
    context = MarketCollector._derive_execution_context(101.2, 5, bars, [], [])
    assert context["breakout_acceptance_score"] == 0


@pytest.mark.parametrize("invalid", [[], _kline(101.2, float("inf")), _kline(101.2, 20) + ["bad-time"]])
def test_broken_bar_cannot_be_skipped_to_confirm_a_breakout(invalid):
    bars = [_kline(100, 10) for _ in range(20)] + [_kline(101.2, 18)] * 3 + [invalid]
    context = MarketCollector._derive_execution_context(101.2, 5, bars, [], [])
    assert context["breakout_acceptance_score"] == context["breakout_volume_ratio"] == 0


def test_cross_sectional_context_uses_only_the_liquid_universe():
    collector = MarketCollector(settings=Settings(min_volume_usdt=100))
    tickers = [
        {"symbol": "BTCUSDT", "quoteVolume": "1000", "priceChangePercent": "2"},
        {"symbol": "ETHUSDT", "quoteVolume": "1000", "priceChangePercent": "6"},
        {"symbol": "SOLUSDT", "quoteVolume": "1000", "priceChangePercent": "-4"},
        {"symbol": "ILLIQUIDUSDT", "quoteVolume": "10", "priceChangePercent": "20"},
    ]

    context = collector._cross_sectional_market_context(tickers)

    assert set(context) == {"BTCUSDT", "ETHUSDT", "SOLUSDT"}
    assert context["ETHUSDT"]["cross_sectional_momentum_percentile"] == 1.0
    assert context["SOLUSDT"]["cross_sectional_momentum_percentile"] == 0.0
    assert context["ETHUSDT"]["btc_relative_return_pct"] == 4.0
    assert context["SOLUSDT"]["btc_relative_return_pct"] == -6.0
    assert context["BTCUSDT"]["market_breadth_score"] == 0.667


def test_risk_adjusted_trend_score_requires_consistent_completed_candle_direction():
    rising_1h = [_kline(100 + index, 10) for index in range(30)]
    rising_4h = [_kline(100 + index * 2, 10) for index in range(20)]
    falling_1h = [_kline(130 - index, 10) for index in range(30)]
    falling_4h = [_kline(140 - index * 2, 10) for index in range(20)]

    assert MarketCollector._risk_adjusted_trend_score(rising_1h, rising_4h) > 0.25
    assert MarketCollector._risk_adjusted_trend_score(falling_1h, falling_4h) < -0.25


def test_wyckoff_context_rejects_high_volume_without_directional_progress():
    candles = [
        _binance_kline(
            open_price=100,
            high=100.5,
            low=99.5,
            close=100,
            volume=10,
            taker_buy_volume=5,
        )
        for _ in range(5)
    ]
    candles.append(
        _binance_kline(
            open_price=100,
            high=100.6,
            low=99.6,
            close=100.1,
            volume=30,
            taker_buy_volume=15,
        )
    )

    context = MarketCollector._wyckoff_context(
        klines_5m=candles,
        price_change_pct=5,
        atr=2,
        breakout_level=101,
    )

    assert context["wyckoff_effort_result_healthy"] is False
    assert context["directional_progress_atr"] < 0.2


def test_wyckoff_context_treats_breakout_and_taker_flow_as_confirmation_score():
    candles = [
        _binance_kline(
            open_price=99.8,
            high=100.5,
            low=99.5,
            close=100,
            volume=10,
            taker_buy_volume=5,
        )
        for _ in range(5)
    ]
    candles.append(
        _binance_kline(
            open_price=100,
            high=103.2,
            low=99.8,
            close=103,
            volume=20,
            taker_buy_volume=12,
        )
    )

    context = MarketCollector._wyckoff_context(
        klines_5m=candles,
        price_change_pct=6,
        atr=2,
        breakout_level=101,
    )

    assert context["wyckoff_effort_result_healthy"] is True
    assert context["wyckoff_confirmation_score"] >= 0.66
    assert context["taker_buy_volume_share"] == 0.6

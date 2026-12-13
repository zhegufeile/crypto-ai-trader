from pathlib import Path

from app.config import Settings
from app.core.signal_engine import SignalEngine
from app.data.schema import Candidate, MarketSnapshot
from app.knowledge.strategy_store import StrategyStore


CARDS_ROOT = Path(__file__).resolve().parents[1] / "obsidian" / "strategy_cards"


def _settings() -> Settings:
    return Settings(
        min_volume_usdt=1_000,
        min_relative_strength_score=0.58,
        min_relative_weakness_score=0.58,
        min_follow_through_score=0.45,
        min_breakout_acceptance_score=0.55,
        min_relative_volume_ratio=1.2,
        min_htf_trend_bias=0.15,
        max_distance_from_breakout_level_atr=0.8,
    )


def _apply_card(card_name: str, snapshot: MarketSnapshot):
    card = StrategyStore(CARDS_ROOT).load(card_name)
    assert card is not None
    engine = SignalEngine(settings=_settings())
    engine.strategy_store.list_cards = lambda: [card]
    candidate = Candidate(snapshot=snapshot, hard_score=60)
    return card, engine._apply_kol_cards(candidate, strategy_tier_mode="core+candidate"), candidate


def test_long_breakout_retest_candidate_requires_confirmed_confluence():
    card, matches, candidate = _apply_card(
        "candidate_breakout_retest_acceptance_long",
        MarketSnapshot(
            symbol="BTCUSDT",
            price=100,
            price_change_pct_24h=6,
            quote_volume_24h=200_000_000,
            funding_rate=0.0001,
            btc_trend="up",
            market_regime="trend_or_acceleration",
            relative_strength_score=0.82,
            follow_through_score=0.76,
            htf_trend_bias=0.55,
            breakout_acceptance_score=0.78,
            relative_volume_ratio=1.8,
            distance_from_breakout_level_atr=0.3,
        ),
    )

    assert card.strategy_tier == "candidate"
    assert [match.name for match in matches] == [card.name]
    assert candidate.hard_score > 60


def test_short_breakdown_retest_candidate_supports_downtrend_retest_regime():
    card, matches, _ = _apply_card(
        "candidate_breakdown_retest_acceptance_short",
        MarketSnapshot(
            symbol="ETHUSDT",
            price=100,
            price_change_pct_24h=-6,
            quote_volume_24h=200_000_000,
            funding_rate=-0.0001,
            btc_trend="down",
            market_regime="downtrend_retest",
            relative_weakness_score=0.83,
            follow_through_score=0.78,
            htf_trend_bias=-0.55,
            breakout_acceptance_score=0.8,
            relative_volume_ratio=1.9,
            distance_from_breakout_level_atr=0.25,
        ),
    )

    assert [match.name for match in matches] == [card.name]


def test_short_candidate_rejects_bullish_higher_timeframe():
    card, matches, candidate = _apply_card(
        "candidate_breakdown_retest_acceptance_short",
        MarketSnapshot(
            symbol="ETHUSDT",
            price=100,
            price_change_pct_24h=-6,
            quote_volume_24h=200_000_000,
            funding_rate=-0.0001,
            btc_trend="down",
            market_regime="downtrend_retest",
            relative_weakness_score=0.83,
            follow_through_score=0.78,
            htf_trend_bias=0.55,
            breakout_acceptance_score=0.8,
            relative_volume_ratio=1.9,
            distance_from_breakout_level_atr=0.25,
        ),
    )

    assert matches == []
    assert candidate.hard_score == 60
    assert any(card.name in reason for reason in candidate.reasons)


def test_legacy_aggressive_card_is_not_enabled_in_core_candidate_mode():
    card = StrategyStore(CARDS_ROOT).load("core_aggressive_theme_breakout")

    assert card is not None
    assert card.strategy_tier == "watchlist"
    assert card.tier_score == 18.0

def test_candidate_only_mode_enables_candidate_and_blocks_core_tiers():
    assert SignalEngine._is_tier_enabled("candidate", "candidate-only") is True
    assert SignalEngine._is_tier_enabled("core", "candidate-only") is False
    assert SignalEngine._is_tier_enabled("watchlist", "candidate-only") is False


def test_strategy_card_allowlist_blocks_non_selected_card():
    card = StrategyStore(CARDS_ROOT).load("candidate_breakout_retest_acceptance_long")
    assert card is not None
    settings = _settings()
    settings.signal_strategy_card_allowlist = ["candidate_breakdown_retest_acceptance_short"]
    engine = SignalEngine(settings=settings)
    engine.strategy_store.list_cards = lambda: [card]
    candidate = Candidate(
        snapshot=MarketSnapshot(
            symbol="BTCUSDT",
            price=100,
            price_change_pct_24h=6,
            quote_volume_24h=200_000_000,
            funding_rate=0.0001,
            btc_trend="up",
            market_regime="trend_or_acceleration",
            relative_strength_score=0.82,
            follow_through_score=0.76,
            htf_trend_bias=0.55,
            breakout_acceptance_score=0.78,
            relative_volume_ratio=1.8,
            distance_from_breakout_level_atr=0.3,
        ),
        hard_score=60,
    )

    matches = engine._apply_kol_cards(candidate, strategy_tier_mode="candidate-only")

    assert matches == []
    assert candidate.hard_score == 60

def test_institutional_long_card_requires_rank_breadth_trend_and_normal_volatility():
    card, matches, _ = _apply_card(
        "candidate_institutional_momentum_retest_long_v2",
        MarketSnapshot(
            symbol="ETHUSDT",
            price=100,
            price_change_pct_24h=6,
            quote_volume_24h=200_000_000,
            funding_rate=0.0001,
            btc_trend="up",
            market_regime="trend_or_acceleration",
            relative_strength_score=0.82,
            cross_sectional_momentum_percentile=0.92,
            btc_relative_return_pct=4.2,
            market_breadth_score=0.68,
            risk_adjusted_trend_score=0.64,
            follow_through_score=0.76,
            htf_trend_bias=0.55,
            breakout_acceptance_score=0.78,
            relative_volume_ratio=1.8,
            atr_pct=0.008,
            distance_from_breakout_level_atr=0.3,
        ),
    )

    assert card.strategy_tier == "candidate"
    assert [match.name for match in matches] == [card.name]


def test_institutional_long_card_rejects_weak_market_breadth():
    card, matches, candidate = _apply_card(
        "candidate_institutional_momentum_retest_long_v2",
        MarketSnapshot(
            symbol="ETHUSDT",
            price=100,
            price_change_pct_24h=6,
            quote_volume_24h=200_000_000,
            funding_rate=0.0001,
            btc_trend="up",
            market_regime="trend_or_acceleration",
            relative_strength_score=0.82,
            cross_sectional_momentum_percentile=0.92,
            btc_relative_return_pct=4.2,
            market_breadth_score=0.48,
            risk_adjusted_trend_score=0.64,
            follow_through_score=0.76,
            htf_trend_bias=0.55,
            breakout_acceptance_score=0.78,
            relative_volume_ratio=1.8,
            atr_pct=0.008,
            distance_from_breakout_level_atr=0.3,
        ),
    )

    assert matches == []
    assert any(card.name in reason for reason in candidate.reasons)


def test_institutional_short_card_requires_broad_risk_adjusted_downtrend():
    card, matches, _ = _apply_card(
        "candidate_institutional_momentum_retest_short_v2",
        MarketSnapshot(
            symbol="SOLUSDT",
            price=100,
            price_change_pct_24h=-7,
            quote_volume_24h=200_000_000,
            funding_rate=-0.0001,
            btc_trend="down",
            market_regime="downtrend_retest",
            relative_weakness_score=0.83,
            cross_sectional_momentum_percentile=0.08,
            btc_relative_return_pct=-4.5,
            market_breadth_score=0.31,
            risk_adjusted_trend_score=-0.67,
            follow_through_score=0.78,
            htf_trend_bias=-0.55,
            breakout_acceptance_score=0.8,
            relative_volume_ratio=1.9,
            atr_pct=0.009,
            distance_from_breakout_level_atr=0.25,
        ),
    )

    assert [match.name for match in matches] == [card.name]


def test_institutional_short_card_rejects_extreme_intraday_volatility():
    card, matches, candidate = _apply_card(
        "candidate_institutional_momentum_retest_short_v2",
        MarketSnapshot(
            symbol="SOLUSDT",
            price=100,
            price_change_pct_24h=-7,
            quote_volume_24h=200_000_000,
            funding_rate=-0.0001,
            btc_trend="down",
            market_regime="downtrend_retest",
            relative_weakness_score=0.83,
            cross_sectional_momentum_percentile=0.08,
            btc_relative_return_pct=-4.5,
            market_breadth_score=0.31,
            risk_adjusted_trend_score=-0.67,
            follow_through_score=0.78,
            htf_trend_bias=-0.55,
            breakout_acceptance_score=0.8,
            relative_volume_ratio=1.9,
            atr_pct=0.04,
            distance_from_breakout_level_atr=0.25,
        ),
    )

    assert matches == []
    assert any(card.name in reason for reason in candidate.reasons)


def test_balanced_wyckoff_v3_accepts_healthy_structure_and_adds_confirmation_bonus():
    card, matches, candidate = _apply_card(
        "candidate_institutional_wyckoff_retest_long_v3",
        MarketSnapshot(
            symbol="ETHUSDT",
            price=100,
            price_change_pct_24h=6,
            quote_volume_24h=200_000_000,
            funding_rate=0.0001,
            btc_trend="up",
            market_regime="trend_or_acceleration",
            relative_strength_score=0.82,
            cross_sectional_momentum_percentile=0.92,
            btc_relative_return_pct=4.2,
            market_breadth_score=0.68,
            risk_adjusted_trend_score=0.64,
            follow_through_score=0.76,
            htf_trend_bias=0.55,
            breakout_acceptance_score=0.78,
            relative_volume_ratio=1.8,
            atr_pct=0.008,
            distance_from_breakout_level_atr=0.3,
            wyckoff_effort_result_healthy=True,
            wyckoff_confirmation_score=0.667,
        ),
    )

    assert [match.name for match in matches] == [card.name]
    assert candidate.hard_score > 60
    assert any("Wyckoff confirmation" in reason for reason in candidate.reasons)


def test_balanced_wyckoff_v3_rejects_explicit_effort_result_failure():
    card, matches, candidate = _apply_card(
        "candidate_institutional_wyckoff_retest_long_v3",
        MarketSnapshot(
            symbol="ETHUSDT",
            price=100,
            price_change_pct_24h=6,
            quote_volume_24h=200_000_000,
            funding_rate=0.0001,
            btc_trend="up",
            market_regime="trend_or_acceleration",
            relative_strength_score=0.82,
            cross_sectional_momentum_percentile=0.92,
            btc_relative_return_pct=4.2,
            market_breadth_score=0.68,
            risk_adjusted_trend_score=0.64,
            follow_through_score=0.76,
            htf_trend_bias=0.55,
            breakout_acceptance_score=0.78,
            relative_volume_ratio=1.8,
            atr_pct=0.008,
            distance_from_breakout_level_atr=0.3,
            wyckoff_effort_result_healthy=False,
        ),
    )

    assert matches == []
    assert any(
        "high-volume moves without directional progress" in reason
        for reason in candidate.reasons
    )

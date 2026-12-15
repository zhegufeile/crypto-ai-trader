from datetime import UTC, datetime
from enum import StrEnum
from math import isfinite

from pydantic import BaseModel, Field


class Direction(StrEnum):
    LONG = "long"
    SHORT = "short"
    NEUTRAL = "neutral"


class StructureType(StrEnum):
    BREAKOUT = "breakout"
    MOMENTUM = "momentum"
    PULLBACK = "pullback"
    SENTIMENT = "sentiment"
    UNKNOWN = "unknown"


class MarketSnapshot(BaseModel):
    symbol: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    price: float
    volume_24h: float = 0
    price_change_pct_24h: float = 0
    quote_volume_24h: float = 0
    oi: float | None = None
    funding_rate: float | None = None
    long_short_ratio: float | None = None
    taker_buy_sell_ratio: float | None = None
    btc_trend: str = "unknown"
    market_regime: str = "unknown"
    reversal_stage: str = "unknown"
    relative_strength_score: float = 0.5
    relative_weakness_score: float = 0.5
    cross_sectional_momentum_percentile: float = 0.5
    btc_relative_return_pct: float = 0.0
    market_breadth_score: float = 0.5
    risk_adjusted_trend_score: float = 0.0
    sector_strength_score: float = 0.5
    retest_quality_score: float = 0.5
    follow_through_score: float = 0.5
    htf_trend_bias: float | None = None
    breakout_acceptance_score: float | None = None
    breakout_volume_ratio: float | None = None
    relative_volume_ratio: float | None = None
    atr: float | None = None
    atr_pct: float | None = None
    wyckoff_effort_result_healthy: bool = True
    wyckoff_confirmation_score: float = 0.0
    taker_buy_volume_share: float | None = None
    retest_volume_ratio: float | None = None
    directional_progress_atr: float | None = None
    distance_from_vwap_atr: float | None = None
    distance_from_breakout_level_atr: float | None = None
    onchain_signal_score: float = 0.0
    onchain_wallet_count: int = 0
    onchain_buy_amount_usd: float = 0.0
    onchain_sold_ratio_percent: float | None = None
    onchain_wallet_types: list[str] = Field(default_factory=list)
    onchain_risk_level: str = "unknown"
    onchain_risk_tags: list[str] = Field(default_factory=list)
    onchain_honeypot: bool = False
    onchain_is_safe_buy: bool | None = None
    onchain_top10_holder_percent: float | None = None
    onchain_dev_holding_percent: float | None = None
    onchain_bundle_holding_percent: float | None = None
    onchain_suspicious_holding_percent: float | None = None
    onchain_liquidity_usd: float | None = None
    source: str = "binance"

    @property
    def expansion_volume_ratio(self) -> float | None:
        """Volume of the confirmed move; legacy snapshots only have the latest volume."""
        ratio = self.breakout_volume_ratio
        if ratio is None:
            ratio = self.relative_volume_ratio
        return ratio if ratio is not None and isfinite(ratio) else None


class Candidate(BaseModel):
    snapshot: MarketSnapshot
    hard_score: float
    tags: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class AnalysisResult(BaseModel):
    symbol: str
    structure: StructureType = StructureType.UNKNOWN
    direction: Direction = Direction.NEUTRAL
    confidence: float = 0
    rr: float = 0
    entry: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    reason: list[str] = Field(default_factory=list)
    management_plan: list[str] = Field(default_factory=list)


class RiskDecision(BaseModel):
    allowed: bool
    reasons: list[str] = Field(default_factory=list)
    position_notional_usdt: float = 0


class TradeSignal(BaseModel):
    symbol: str
    direction: Direction
    confidence: float
    rr: float
    score: float
    entry: float
    stop_loss: float
    take_profit: float
    structure: StructureType
    reasons: list[str] = Field(default_factory=list)
    management_plan: list[str] = Field(default_factory=list)
    primary_strategy_name: str | None = None
    matched_strategy_names: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class StrategyMatchDiagnostic(BaseModel):
    name: str
    tier: str = "watchlist"
    tier_score: float = 0.0
    applied_bonus: float = 0.0
    weight_multiplier: float = 1.0
    symbol_match: bool = False
    notes: list[str] = Field(default_factory=list)


class CandidateDiagnostic(BaseModel):
    symbol: str
    snapshot: MarketSnapshot
    hard_score: float
    tags: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    analysis: AnalysisResult
    risk: RiskDecision
    tradeable: bool
    rejection_reason: str | None = None
    signal: TradeSignal | None = None
    strategy_tier_mode: str = "all"
    strategy_matches: list[StrategyMatchDiagnostic] = Field(default_factory=list)

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.knowledge.strategy_store import StrategyStore
from app.knowledge.tiering import compute_strategy_tier
from app.storage.db import get_session
from app.storage.repositories import StrategyMetricRepository, TradeRepository

router = APIRouter(prefix="/strategy-cards", tags=["strategy-cards"])


class StrategyCardStatsResponse(BaseModel):
    name: str
    description: str = ""
    market: str = "any"
    timeframe: str = "any"
    creator: str = "unknown"
    confidence_bias: float = 0.0
    preferred_symbols: list[str] = Field(default_factory=list)
    avoided_symbols: list[str] = Field(default_factory=list)
    preferred_market_states: list[str] = Field(default_factory=list)
    entry_conditions: list[str] = Field(default_factory=list)
    exit_conditions: list[str] = Field(default_factory=list)
    invalidation_conditions: list[str] = Field(default_factory=list)
    risk_notes: list[str] = Field(default_factory=list)
    historical_win_rate: float | None = None
    historical_rr: float | None = None
    sample_size: int = 0
    strategy_tier: str = "watchlist"
    tier_score: float = 0
    tier_rationale: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    source_posts: int = 0
    updated_at: str | None = None
    wins: int = 0
    losses: int = 0
    total_rr: float = 0
    avg_hold_hours: float = 0
    tp1_hit_rate: float = 0
    tp2_hit_rate: float = 0
    breakeven_exit_rate: float = 0
    max_drawdown_rr: float = 0


class StrategyLeaderboardEntry(StrategyCardStatsResponse):
    rank_score: float = 0
    tier: str = "watchlist"
    rationale: list[str] = Field(default_factory=list)


def _build_card_response(card, metrics, trade_metrics: dict | None = None) -> StrategyCardStatsResponse:
    effective_metrics = trade_metrics or metrics
    tier_decision = compute_strategy_tier(
        sample_size=_metric_value(effective_metrics, "sample_size", card.sample_size),
        win_rate=_metric_value(effective_metrics, "win_rate", card.historical_win_rate or 0),
        avg_rr=_metric_value(effective_metrics, "avg_rr", card.historical_rr or 0),
        tp1_hit_rate=_metric_value(effective_metrics, "tp1_hit_rate", 0),
        tp2_hit_rate=_metric_value(effective_metrics, "tp2_hit_rate", 0),
        breakeven_exit_rate=_metric_value(effective_metrics, "breakeven_exit_rate", 0),
        max_drawdown_rr=_metric_value(effective_metrics, "max_drawdown_rr", 0),
    )
    stored_tier = getattr(card, "strategy_tier", "watchlist")
    stored_score = getattr(card, "tier_score", 0.0)
    stored_rationale = getattr(card, "tier_rationale", [])
    if stored_tier == "watchlist" and stored_score == 0 and not stored_rationale:
        effective_tier = tier_decision.tier
        effective_score = tier_decision.score
        effective_rationale = tier_decision.rationale
    else:
        effective_tier = stored_tier
        effective_score = stored_score
        effective_rationale = stored_rationale or tier_decision.rationale
    return StrategyCardStatsResponse(
        name=card.name,
        description=card.description,
        market=card.market,
        timeframe=card.timeframe,
        creator=card.creator,
        confidence_bias=card.confidence_bias,
        preferred_symbols=card.preferred_symbols,
        avoided_symbols=card.avoided_symbols,
        preferred_market_states=card.preferred_market_states,
        entry_conditions=card.entry_conditions,
        exit_conditions=card.exit_conditions,
        invalidation_conditions=card.invalidation_conditions,
        risk_notes=card.risk_notes,
        historical_win_rate=_metric_value(effective_metrics, "win_rate", card.historical_win_rate),
        historical_rr=_metric_value(effective_metrics, "avg_rr", card.historical_rr),
        sample_size=_metric_value(effective_metrics, "sample_size", card.sample_size),
        strategy_tier=effective_tier,
        tier_score=effective_score,
        tier_rationale=effective_rationale,
        tags=card.tags,
        source_posts=card.source_posts,
        updated_at=card.updated_at.isoformat(),
        wins=_metric_value(effective_metrics, "wins", 0),
        losses=_metric_value(effective_metrics, "losses", 0),
        total_rr=_metric_value(effective_metrics, "total_rr", 0),
        avg_hold_hours=_metric_value(effective_metrics, "avg_hold_hours", 0),
        tp1_hit_rate=_metric_value(effective_metrics, "tp1_hit_rate", 0),
        tp2_hit_rate=_metric_value(effective_metrics, "tp2_hit_rate", 0),
        breakeven_exit_rate=_metric_value(effective_metrics, "breakeven_exit_rate", 0),
        max_drawdown_rr=_metric_value(effective_metrics, "max_drawdown_rr", 0),
    )


def _metric_value(metrics, key: str, default):
    if metrics is None:
        return default
    if isinstance(metrics, dict):
        return metrics.get(key, default)
    return getattr(metrics, key, default)


def _build_trade_metrics(trades: list) -> dict[str, dict]:
    stats: dict[str, dict] = {}
    for trade in trades:
        if trade.status not in {"closed", "cancelled"}:
            continue
        strategy_name = trade.primary_strategy_name or next(
            (name for name in (trade.matched_strategy_names or []) if name),
            None,
        )
        if not strategy_name:
            continue
        entry = stats.setdefault(
            strategy_name,
            {
                "sample_size": 0,
                "wins": 0,
                "losses": 0,
                "total_rr": 0.0,
                "hold_hours_total": 0.0,
                "tp1_hits": 0,
                "tp2_hits": 0,
                "breakeven_exits": 0,
                "max_drawdown_rr": 0.0,
            },
        )
        pnl = float(trade.realized_pnl_usdt or 0.0)
        rr = _trade_rr(trade, pnl)
        entry["sample_size"] += 1
        entry["total_rr"] += rr
        entry["max_drawdown_rr"] = min(entry["max_drawdown_rr"], rr)
        if pnl > 0:
            entry["wins"] += 1
        elif pnl < 0:
            entry["losses"] += 1
        if trade.tp1_hit:
            entry["tp1_hits"] += 1
        if trade.tp2_hit:
            entry["tp2_hits"] += 1
        if pnl == 0:
            entry["breakeven_exits"] += 1
        if trade.closed_at and trade.opened_at:
            entry["hold_hours_total"] += max((trade.closed_at - trade.opened_at).total_seconds() / 3600, 0)

    results: dict[str, dict] = {}
    for strategy_name, entry in stats.items():
        sample_size = entry["sample_size"]
        if sample_size <= 0:
            continue
        results[strategy_name] = {
            "sample_size": sample_size,
            "win_rate": round(entry["wins"] / sample_size, 4),
            "avg_rr": round(entry["total_rr"] / sample_size, 4),
            "total_rr": round(entry["total_rr"], 4),
            "wins": entry["wins"],
            "losses": entry["losses"],
            "avg_hold_hours": round(entry["hold_hours_total"] / sample_size, 4),
            "tp1_hit_rate": round(entry["tp1_hits"] / sample_size, 4),
            "tp2_hit_rate": round(entry["tp2_hits"] / sample_size, 4),
            "breakeven_exit_rate": round(entry["breakeven_exits"] / sample_size, 4),
            "max_drawdown_rr": round(entry["max_drawdown_rr"], 4),
        }
    return results


def _trade_rr(trade, pnl: float) -> float:
    if not trade.entry:
        return 0.0
    risk_pct = abs(float(trade.entry) - float(trade.initial_stop_loss or trade.stop_loss)) / float(trade.entry)
    risk_usdt = float(trade.notional_usdt or 0.0) * risk_pct
    if risk_usdt <= 0:
        return 0.0
    return round(pnl / risk_usdt, 4)


def _leaderboard_score(card: StrategyCardStatsResponse) -> float:
    return round(card.tier_score, 3)


def _leaderboard_tier(card: StrategyCardStatsResponse, rank_score: float) -> str:
    return card.strategy_tier


def _leaderboard_rationale(card: StrategyCardStatsResponse) -> list[str]:
    return card.tier_rationale


@router.get("", response_model=list[StrategyCardStatsResponse])
def list_strategy_cards(session: Session = Depends(get_session)) -> list[StrategyCardStatsResponse]:
    store = StrategyStore()
    metrics_repo = StrategyMetricRepository(session)
    trade_metrics = _build_trade_metrics(TradeRepository(session).list_all_trades(limit=5000))
    cards = []
    for card in store.list_cards():
        metrics = metrics_repo.get_by_strategy_name(card.name)
        cards.append(_build_card_response(card, metrics, trade_metrics.get(card.name)))
    return sorted(cards, key=lambda item: (item.historical_win_rate or 0, item.sample_size), reverse=True)


@router.get("/leaderboard", response_model=list[StrategyLeaderboardEntry])
def get_strategy_leaderboard(limit: int = 10, session: Session = Depends(get_session)) -> list[StrategyLeaderboardEntry]:
    store = StrategyStore()
    metrics_repo = StrategyMetricRepository(session)
    trade_metrics = _build_trade_metrics(TradeRepository(session).list_all_trades(limit=5000))
    rows: list[StrategyLeaderboardEntry] = []
    for card in store.list_cards():
        metrics = metrics_repo.get_by_strategy_name(card.name)
        response = _build_card_response(card, metrics, trade_metrics.get(card.name))
        rank_score = _leaderboard_score(response)
        rows.append(
            StrategyLeaderboardEntry(
                **response.model_dump(),
                rank_score=rank_score,
                tier=_leaderboard_tier(response, rank_score),
                rationale=_leaderboard_rationale(response),
            )
        )
    rows.sort(key=lambda item: (item.tier == "core", item.tier == "candidate", item.rank_score), reverse=True)
    return rows[:limit]


@router.get("/{name}", response_model=StrategyCardStatsResponse)
def get_strategy_card(name: str, session: Session = Depends(get_session)) -> StrategyCardStatsResponse:
    store = StrategyStore()
    card = store.load(name)
    if card is None:
        raise HTTPException(status_code=404, detail="strategy card not found")
    metrics = StrategyMetricRepository(session).get_by_strategy_name(card.name)
    trade_metrics = _build_trade_metrics(TradeRepository(session).list_all_trades(limit=5000))
    return _build_card_response(card, metrics, trade_metrics.get(card.name))

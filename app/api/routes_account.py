from datetime import UTC, datetime, timedelta
from math import sqrt

from fastapi import APIRouter, Depends
from sqlmodel import Session

from app.config import get_settings
from app.core.live_trader import BinanceLiveTrader
from app.core.simulator import ACTIVE_TRADE_STATUSES
from app.api.routes_positions import _reconcile_live_positions
from app.storage.db import get_session
from app.storage.repositories import TradeFeeRepository, TradeRepository

router = APIRouter(prefix="/account", tags=["account"])


@router.get("/summary")
def get_account_summary(session: Session = Depends(get_session)) -> dict:
    _reconcile_live_positions(session)
    settings = get_settings()
    trades = TradeRepository(session).list_all_trades(limit=None)
    fee_repo = TradeFeeRepository(session)
    active = [trade for trade in trades if trade.status in ACTIVE_TRADE_STATUSES]
    closed = [trade for trade in trades if trade.status == "closed"]
    cancelled_count = sum(trade.status == "cancelled" for trade in trades)
    pending = [trade for trade in trades if trade.status in {"pending_entry", "entry_in_progress"}]

    realized_pnl = round(sum(trade.realized_pnl_usdt for trade in trades if trade.status != "cancelled"), 4)
    unrealized_pnl = round(sum(trade.unrealized_pnl_usdt for trade in active), 4)
    total_fees = round(fee_repo.sum_all(), 4)
    equity = round(settings.simulation_starting_balance_usdt + realized_pnl + unrealized_pnl - total_fees, 4)
    capital_in_use = round(sum(trade.remaining_notional_usdt for trade in active), 4)
    available_balance = round(equity - capital_in_use, 4)
    exchange_account_warning = None

    if not settings.use_simulation:
        try:
            live_trader = BinanceLiveTrader(settings=settings)
            account = live_trader._signed_request("GET", "/fapi/v2/account", {})
            equity = round(float(account.get("totalWalletBalance", equity) or equity), 4)
            available_balance = round(float(account.get("availableBalance", available_balance) or available_balance), 4)
            unrealized_pnl = round(float(account.get("totalUnrealizedProfit", unrealized_pnl) or unrealized_pnl), 4)
            capital_in_use = round(max(equity - available_balance, 0), 4)
        except Exception as exc:
            exchange_account_warning = str(exc)

    open_position_count = len([trade for trade in active if trade.status in {"open", "partial"}])

    cutoff_24h = datetime.now(UTC) - timedelta(hours=24)
    fees_24h = round(fee_repo.sum_since(cutoff_24h), 4)
    realized_pnl_24h = round(
        sum(
            trade.realized_pnl_usdt
            for trade in closed
            if (trade.closed_at or trade.updated_at or trade.opened_at) >= cutoff_24h
        ),
        4,
    )

    winning_closed = [trade for trade in closed if trade.net_realized_pnl_usdt > 0]
    closed_count = len(closed)
    win_rate = round((len(winning_closed) / closed_count), 4) if closed_count else 0.0

    equity_curve = _build_equity_curve(
        starting_balance=settings.simulation_starting_balance_usdt,
        closed_trades=closed,
        current_equity=equity,
    )
    strategy_attribution = _build_strategy_attribution(trades)
    strategy_trial = _build_strategy_trial(
        trades=trades,
        strategy_names=settings.signal_strategy_card_allowlist,
        target_win_rate=settings.strategy_trial_target_win_rate,
        preferred_win_rate=settings.strategy_trial_preferred_win_rate,
        exceptional_win_rate=settings.strategy_trial_exceptional_win_rate,
        min_confidence_bound=settings.strategy_trial_min_confidence_bound,
        min_closed_trades=settings.strategy_trial_min_closed_trades,
        confidence_z=settings.strategy_trial_confidence_z,
        require_confidence_bound=settings.strategy_trial_require_confidence_bound,
    )

    return {
        "mode": "simulation" if settings.use_simulation else "live",
        "starting_balance_usdt": round(settings.simulation_starting_balance_usdt, 4),
        "equity_usdt": equity,
        "available_balance_usdt": available_balance,
        "capital_in_use_usdt": capital_in_use,
        "realized_pnl_usdt": realized_pnl,
        "unrealized_pnl_usdt": unrealized_pnl,
        "total_pnl_usdt": round(realized_pnl + unrealized_pnl, 4),
        "net_pnl_usdt": round(realized_pnl + unrealized_pnl - total_fees, 4),
        "total_fees_usdt": total_fees,
        "fees_24h_usdt": fees_24h,
        "realized_pnl_24h_usdt": realized_pnl_24h,
        "open_positions": open_position_count,
        "pending_positions": len(pending),
        "closed_trades": closed_count,
        "cancelled_trades": cancelled_count,
        "win_rate": win_rate,
        "equity_curve": equity_curve,
        "strategy_attribution": strategy_attribution,
        "strategy_trial": strategy_trial,
        "exchange_account_warning": exchange_account_warning,
        "updated_at": datetime.now(UTC).isoformat(),
    }


def _build_equity_curve(*, starting_balance: float, closed_trades: list, current_equity: float) -> list[dict]:
    if not closed_trades:
        return [{"time": datetime.now(UTC).isoformat(), "equity": round(current_equity, 4)}]

    ordered = sorted(
        closed_trades,
        key=lambda trade: trade.closed_at or trade.updated_at or trade.opened_at,
    )
    running = float(starting_balance) + sum(trade.net_realized_pnl_usdt for trade in ordered[:-40])
    points: list[dict] = []
    for trade in ordered[-40:]:
        running += trade.net_realized_pnl_usdt
        points.append(
            {
                "time": (trade.closed_at or trade.updated_at or trade.opened_at).isoformat(),
                "equity": round(running, 4),
            }
        )

    if not points or points[-1]["equity"] != round(current_equity, 4):
        points.append({"time": datetime.now(UTC).isoformat(), "equity": round(current_equity, 4)})
    return points


def _build_strategy_attribution(trades: list) -> list[dict]:
    summary: dict[str, dict] = {}
    for trade in trades:
        if trade.status == "cancelled":
            continue
        fallback_strategy = next((name for name in (trade.matched_strategy_names or []) if name), None)
        key = trade.primary_strategy_name or fallback_strategy or "unattributed"
        entry = summary.setdefault(
            key,
            {
                "strategy_name": key,
                "matched_strategy_names": set(),
                "closed_trades": 0,
                "open_trades": 0,
                "wins": 0,
                "losses": 0,
                "realized_pnl_usdt": 0.0,
                "unrealized_pnl_usdt": 0.0,
                "total_fees_usdt": 0.0,
                "symbols": set(),
            },
        )
        entry["matched_strategy_names"].update(
            name for name in (trade.matched_strategy_names or []) if name and name != key
        )
        entry["symbols"].add(trade.symbol)
        entry["realized_pnl_usdt"] += float(trade.realized_pnl_usdt or 0.0)
        entry["unrealized_pnl_usdt"] += float(trade.unrealized_pnl_usdt or 0.0)
        entry["total_fees_usdt"] += float(trade.fees_paid_usdt or 0.0)
        if trade.is_active:
            entry["open_trades"] += 1
        if trade.status == "closed":
            entry["closed_trades"] += 1
            if trade.net_realized_pnl_usdt > 0:
                entry["wins"] += 1
            elif trade.net_realized_pnl_usdt < 0:
                entry["losses"] += 1

    results: list[dict] = []
    for entry in summary.values():
        closed_trades = entry["closed_trades"]
        total_pnl = entry["realized_pnl_usdt"] + entry["unrealized_pnl_usdt"]
        win_rate = (entry["wins"] / closed_trades) if closed_trades else 0.0
        results.append(
            {
                "strategy_name": entry["strategy_name"],
                "matched_strategy_names": sorted(entry["matched_strategy_names"]),
                "symbols": sorted(entry["symbols"]),
                "closed_trades": closed_trades,
                "open_trades": entry["open_trades"],
                "wins": entry["wins"],
                "losses": entry["losses"],
                "win_rate": round(win_rate, 4),
                "realized_pnl_usdt": round(entry["realized_pnl_usdt"], 4),
                "unrealized_pnl_usdt": round(entry["unrealized_pnl_usdt"], 4),
                "total_fees_usdt": round(entry["total_fees_usdt"], 4),
                "total_pnl_usdt": round(total_pnl, 4),
                "net_pnl_usdt": round(total_pnl - entry["total_fees_usdt"], 4),
            }
        )
    results.sort(key=lambda item: (item["total_pnl_usdt"], item["realized_pnl_usdt"]), reverse=True)
    return results[:20]


def _build_strategy_trial(
    *,
    trades: list,
    strategy_names: list[str],
    target_win_rate: float,
    preferred_win_rate: float,
    exceptional_win_rate: float,
    min_confidence_bound: float,
    min_closed_trades: int,
    confidence_z: float,
    require_confidence_bound: bool,
) -> dict:
    allowed = {name for name in strategy_names if name}
    trial_trades = [
        trade
        for trade in trades
        if _primary_strategy_name(trade) in allowed
    ]
    closed = [trade for trade in trial_trades if trade.status == "closed"]
    wins = sum(1 for trade in closed if trade.net_realized_pnl_usdt > 0)
    losses = sum(1 for trade in closed if trade.net_realized_pnl_usdt < 0)
    closed_count = len(closed)
    win_rate = (wins / closed_count) if closed_count else 0.0
    win_rate_lower_bound = _wilson_lower_bound(wins, closed_count, confidence_z)
    net_realized_pnl = sum(trade.net_realized_pnl_usdt for trade in closed)
    per_strategy = [
        _build_single_strategy_trial(
            strategy_name=name,
            trades=[trade for trade in trial_trades if _primary_strategy_name(trade) == name],
            target_win_rate=target_win_rate,
            preferred_win_rate=preferred_win_rate,
            exceptional_win_rate=exceptional_win_rate,
            min_confidence_bound=min_confidence_bound,
            min_closed_trades=min_closed_trades,
            confidence_z=confidence_z,
            require_confidence_bound=require_confidence_bound,
        )
        for name in sorted(allowed)
    ]
    sample_target_met = bool(per_strategy) and all(item["sample_target_met"] for item in per_strategy)
    win_rate_target_met = bool(per_strategy) and all(item["win_rate_target_met"] for item in per_strategy)
    confidence_target_met = bool(per_strategy) and all(item["confidence_target_met"] for item in per_strategy)
    positive_after_fees = bool(per_strategy) and all(item["positive_after_fees"] for item in per_strategy)

    return {
        "enabled": bool(allowed),
        "strategy_names": sorted(allowed),
        "target_win_rate": round(target_win_rate, 4),
        "minimum_win_rate": round(target_win_rate, 4),
        "preferred_win_rate": round(preferred_win_rate, 4),
        "exceptional_win_rate": round(exceptional_win_rate, 4),
        "min_confidence_bound": round(min_confidence_bound, 4),
        "performance_tier": _trial_performance_tier(
            closed_count=closed_count,
            win_rate=win_rate,
            min_closed_trades=min_closed_trades,
            minimum_win_rate=target_win_rate,
            preferred_win_rate=preferred_win_rate,
            exceptional_win_rate=exceptional_win_rate,
        ),
        "min_closed_trades": min_closed_trades,
        "confidence_z": round(confidence_z, 4),
        "require_confidence_bound": require_confidence_bound,
        "closed_trades": closed_count,
        "wins": wins,
        "losses": losses,
        "win_rate": round(win_rate, 4),
        "win_rate_lower_confidence_bound": round(win_rate_lower_bound, 4),
        "net_realized_pnl_after_fees_usdt": round(net_realized_pnl, 4),
        "sample_target_met": sample_target_met,
        "win_rate_target_met": win_rate_target_met,
        "confidence_target_met": confidence_target_met,
        "positive_after_fees": positive_after_fees,
        "per_strategy": per_strategy,
        "ready_for_live_review": bool(
            allowed
            and sample_target_met
            and win_rate_target_met
            and confidence_target_met
            and positive_after_fees
        ),
    }


def _build_single_strategy_trial(
    *,
    strategy_name: str,
    trades: list,
    target_win_rate: float,
    preferred_win_rate: float,
    exceptional_win_rate: float,
    min_confidence_bound: float,
    min_closed_trades: int,
    confidence_z: float,
    require_confidence_bound: bool,
) -> dict:
    closed = [trade for trade in trades if trade.status == "closed"]
    wins = sum(1 for trade in closed if trade.net_realized_pnl_usdt > 0)
    losses = sum(1 for trade in closed if trade.net_realized_pnl_usdt < 0)
    closed_count = len(closed)
    win_rate = (wins / closed_count) if closed_count else 0.0
    win_rate_lower_bound = _wilson_lower_bound(wins, closed_count, confidence_z)
    net_realized_pnl = sum(trade.net_realized_pnl_usdt for trade in closed)
    sample_target_met = closed_count >= min_closed_trades
    win_rate_target_met = closed_count > 0 and win_rate >= target_win_rate
    confidence_target_met = (
        not require_confidence_bound
        or (closed_count > 0 and win_rate_lower_bound >= min_confidence_bound)
    )
    positive_after_fees = net_realized_pnl > 0
    return {
        "strategy_name": strategy_name,
        "closed_trades": closed_count,
        "wins": wins,
        "losses": losses,
        "win_rate": round(win_rate, 4),
        "performance_tier": _trial_performance_tier(
            closed_count=closed_count,
            win_rate=win_rate,
            min_closed_trades=min_closed_trades,
            minimum_win_rate=target_win_rate,
            preferred_win_rate=preferred_win_rate,
            exceptional_win_rate=exceptional_win_rate,
        ),
        "win_rate_lower_confidence_bound": round(win_rate_lower_bound, 4),
        "net_realized_pnl_after_fees_usdt": round(net_realized_pnl, 4),
        "sample_target_met": sample_target_met,
        "win_rate_target_met": win_rate_target_met,
        "confidence_target_met": confidence_target_met,
        "positive_after_fees": positive_after_fees,
        "ready_for_live_review": bool(
            sample_target_met
            and win_rate_target_met
            and confidence_target_met
            and positive_after_fees
        ),
    }


def _trial_performance_tier(
    *,
    closed_count: int,
    win_rate: float,
    min_closed_trades: int,
    minimum_win_rate: float,
    preferred_win_rate: float,
    exceptional_win_rate: float,
) -> str:
    if closed_count < min_closed_trades:
        return "collecting"
    if win_rate >= exceptional_win_rate:
        return "exceptional"
    if win_rate >= preferred_win_rate:
        return "target"
    if win_rate >= minimum_win_rate:
        return "acceptable"
    return "below_minimum"


def _wilson_lower_bound(wins: int, total: int, z: float = 1.96) -> float:
    if total <= 0:
        return 0.0
    rate = wins / total
    z_squared = z * z
    denominator = 1 + z_squared / total
    centre = rate + z_squared / (2 * total)
    margin = z * sqrt((rate * (1 - rate) + z_squared / (4 * total)) / total)
    return max(0.0, min(1.0, (centre - margin) / denominator))


def _primary_strategy_name(trade) -> str | None:
    return trade.primary_strategy_name or next(
        (name for name in (trade.matched_strategy_names or []) if name),
        None,
    )

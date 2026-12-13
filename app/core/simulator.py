from datetime import UTC, datetime
from math import isfinite
from uuid import uuid4

from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.data.schema import MarketSnapshot, TradeSignal


ACTIVE_TRADE_STATUSES = {"pending_entry", "entry_in_progress", "open", "partial"}
FINAL_TRADE_STATUSES = {"closed", "cancelled"}


class SimulatedTrade(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    symbol: str
    direction: str
    structure: str
    entry: float
    stop_loss: float
    take_profit: float
    notional_usdt: float
    quantity: float = 0
    remaining_notional_usdt: float
    remaining_quantity: float = 0
    initial_stop_loss: float
    current_stop_loss: float
    tp1_price: float
    tp2_price: float
    tp1_hit: bool = False
    tp2_hit: bool = False
    tp1_size_pct: float = 0.40
    tp2_size_pct: float = 0.35
    remaining_size_pct: float = 1.0
    status: str = "open"
    entry_mode: str = "market"
    entry_confirmed: bool = True
    confirmation_required: bool = False
    break_even_armed: bool = False
    trail_active: bool = False
    opened_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    closed_at: datetime | None = None
    last_price: float | None = None
    max_price_seen: float | None = None
    min_price_seen: float | None = None
    pnl_usdt: float = 0
    realized_pnl_usdt: float = 0
    unrealized_pnl_usdt: float = 0
    fees_paid_usdt: float = 0
    exit_reason: str | None = None
    management_plan: list[str] = Field(default_factory=list)
    primary_strategy_name: str | None = None
    matched_strategy_names: list[str] = Field(default_factory=list)

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_TRADE_STATUSES

    @property
    def net_realized_pnl_usdt(self) -> float:
        return round(self.realized_pnl_usdt - self.fees_paid_usdt, 6)


class Simulator:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def open_trade(self, signal: TradeSignal, notional_usdt: float) -> SimulatedTrade:
        confirmation_required = signal.structure.value in {"breakout", "momentum"}
        if self.settings.live_force_immediate_entry_for_testing:
            confirmation_required = False
        entry_mode = "confirm_breakout_hold" if confirmation_required else "market"
        risk_unit = abs(signal.entry - signal.stop_loss)
        tp1_price = self._offset_price(signal.entry, signal.direction.value, risk_unit * 1.0)
        tp2_price = self._offset_price(signal.entry, signal.direction.value, risk_unit * 2.0)
        now = datetime.now(UTC)
        trade = SimulatedTrade(
            symbol=signal.symbol,
            direction=signal.direction.value,
            structure=signal.structure.value,
            entry=signal.entry,
            stop_loss=signal.stop_loss,
            take_profit=signal.take_profit,
            notional_usdt=notional_usdt,
            quantity=round(notional_usdt / signal.entry, 8) if signal.entry else 0,
            remaining_notional_usdt=notional_usdt,
            remaining_quantity=round(notional_usdt / signal.entry, 8) if signal.entry else 0,
            initial_stop_loss=signal.stop_loss,
            current_stop_loss=signal.stop_loss,
            tp1_price=tp1_price,
            tp2_price=tp2_price,
            status="pending_entry" if confirmation_required else "open",
            entry_mode=entry_mode,
            entry_confirmed=not confirmation_required,
            confirmation_required=confirmation_required,
            opened_at=now,
            updated_at=now,
            last_price=signal.entry,
            max_price_seen=signal.entry,
            min_price_seen=signal.entry,
            management_plan=signal.management_plan,
            primary_strategy_name=signal.primary_strategy_name,
            matched_strategy_names=signal.matched_strategy_names,
        )
        if not confirmation_required and self.settings.use_simulation:
            self._charge_fee(trade, notional_usdt)
        return trade

    def update_trade(self, trade: SimulatedTrade, snapshot: MarketSnapshot) -> SimulatedTrade:
        if not trade.is_active:
            return trade

        price = snapshot.price
        if not isfinite(price) or price <= 0 or snapshot.source == "live_trade_fallback":
            if trade.status in {"pending_entry", "entry_in_progress"} and not self._pending_expired(trade):
                self._wait_for_confirmation(trade)
            return trade
        trade.updated_at = datetime.now(UTC)
        trade.last_price = price
        trade.max_price_seen = price if trade.max_price_seen is None else max(trade.max_price_seen, price)
        trade.min_price_seen = price if trade.min_price_seen is None else min(trade.min_price_seen, price)

        if trade.status in {"pending_entry", "entry_in_progress"}:
            return self._update_pending_trade(trade, snapshot)

        if self._has_security_exit(snapshot):
            self.record_close(trade, price, "security risk invalidated the trade")
            return trade

        if self._follow_through_failed(trade, snapshot):
            self.record_close(trade, price, "follow-through failed after entry")
            return trade

        self.update_profit_lock(trade, snapshot, price=price)

        if self._stop_triggered(trade, price):
            self.record_close(trade, price, self._stop_exit_reason(trade))
            return trade

        trade.unrealized_pnl_usdt = self._pnl_for_fraction(
            trade.direction,
            trade.entry,
            price,
            trade.remaining_notional_usdt,
        )
        trade.pnl_usdt = trade.realized_pnl_usdt + trade.unrealized_pnl_usdt
        return trade

    def _update_pending_trade(self, trade: SimulatedTrade, snapshot: MarketSnapshot) -> SimulatedTrade:
        price = snapshot.price
        if self._pending_expired(trade):
            return trade
        if self._stop_triggered(trade, price) or self._has_security_exit(snapshot):
            self._cancel_trade(trade, "setup failed before entry confirmation")
            return trade
        if self._price_reached(trade.direction, price, trade.tp1_price):
            self._cancel_trade(trade, "first target reached before entry confirmation")
            return trade

        if self._entry_confirmation_passed(trade, snapshot):
            # Keep the signal's absolute stop and targets. Never book a pre-fill move.
            remaining_reward = abs(trade.take_profit - price)
            risk = abs(price - trade.current_stop_loss)
            if risk <= 0 or remaining_reward < self.settings.min_rr * risk:
                self._cancel_trade(trade, "reward/risk below minimum at confirmation price")
                return trade
            trade.entry = price
            trade.quantity = trade.remaining_quantity = round(trade.notional_usdt / price, 8)
            trade.min_price_seen = trade.max_price_seen = price
            trade.status = "open"
            trade.entry_confirmed = True
            if self.settings.use_simulation:
                self._charge_fee(trade, trade.notional_usdt)
            trade.unrealized_pnl_usdt = trade.pnl_usdt = 0
            return trade

        self._wait_for_confirmation(trade)
        return trade

    def _pending_expired(self, trade: SimulatedTrade) -> bool:
        age_minutes = (datetime.now(UTC) - trade.opened_at).total_seconds() / 60
        if age_minutes >= self.settings.pending_entry_timeout_minutes:
            self._cancel_trade(trade, "entry confirmation timed out")
            return True
        return False

    @staticmethod
    def _wait_for_confirmation(trade: SimulatedTrade) -> None:
        trade.unrealized_pnl_usdt = 0
        trade.pnl_usdt = 0
        trade.status = "pending_entry"

    def _entry_confirmation_passed(self, trade: SimulatedTrade, snapshot: MarketSnapshot) -> bool:
        if snapshot.source == "live_trade_fallback" or not isfinite(snapshot.price) or snapshot.price <= 0:
            return False
        if trade.structure == "breakout":
            acceptance = snapshot.breakout_acceptance_score or 0.0
            if not (0 < acceptance <= 1 and acceptance >= self.settings.min_breakout_acceptance_score):
                return False
            if not (snapshot.expansion_volume_ratio or 0.0) >= max(1.0, self.settings.min_relative_volume_ratio):
                return False
            if (snapshot.price_change_pct_24h < 0) != (trade.direction == "short"):
                return False
            if not snapshot.wyckoff_effort_result_healthy or self._has_security_exit(snapshot):
                return False
        if trade.direction == "long":
            price_ok = snapshot.price >= trade.entry
        else:
            price_ok = snapshot.price <= trade.entry
        follow_ok = snapshot.follow_through_score >= self.settings.min_follow_through_score
        retest_ok = snapshot.retest_quality_score >= self.settings.min_retest_quality_score
        return price_ok and (follow_ok or retest_ok)

    def _follow_through_failed(self, trade: SimulatedTrade, snapshot: MarketSnapshot) -> bool:
        if trade.structure not in {"breakout", "momentum"}:
            return False
        if trade.tp1_hit:
            return False
        weak_follow = snapshot.follow_through_score < 0.25
        if trade.direction == "long":
            return weak_follow and snapshot.price <= trade.entry * 0.998
        return weak_follow and snapshot.price >= trade.entry * 1.002

    def update_profit_lock(self, trade: SimulatedTrade, snapshot: MarketSnapshot, *, price: float) -> None:
        if not trade.tp1_hit and self._price_reached(trade.direction, price, trade.tp1_price):
            trade.tp1_hit = True
            trade.break_even_armed = True
            trade.current_stop_loss = self._better_stop(trade.direction, trade.current_stop_loss, trade.tp1_price)
            trade.status = "open"

        if trade.tp1_hit and not trade.tp2_hit and self._price_reached(trade.direction, price, trade.tp2_price):
            trade.tp2_hit = True
            trade.current_stop_loss = self._better_stop(trade.direction, trade.current_stop_loss, trade.tp2_price)
            trade.status = "open"

        if trade.tp2_hit and not trade.trail_active and self._price_reached(trade.direction, price, trade.take_profit):
            trade.trail_active = True
            trade.status = "open"

        if trade.trail_active:
            trade.current_stop_loss = self._better_stop(
                trade.direction,
                trade.current_stop_loss,
                self._target_trailing_stop(trade, snapshot),
            )

    def record_close(
        self, trade: SimulatedTrade, exit_price: float, reason: str, *, closed_at: datetime | None = None
    ) -> None:
        """Apply fill accounting only; the live caller handles exchange execution."""
        if trade.remaining_notional_usdt > 0:
            exit_notional = trade.remaining_notional_usdt
            if self.settings.use_simulation and trade.entry > 0:
                exit_notional *= exit_price / trade.entry
            self._charge_fee(trade, exit_notional)
            trade.realized_pnl_usdt += self._pnl_for_fraction(
                trade.direction,
                trade.entry,
                exit_price,
                trade.remaining_notional_usdt,
            )
        trade.remaining_notional_usdt = 0
        trade.remaining_quantity = 0
        trade.remaining_size_pct = 0
        trade.unrealized_pnl_usdt = 0
        trade.pnl_usdt = trade.realized_pnl_usdt
        trade.status = "closed"
        trade.closed_at = closed_at if closed_at is not None else datetime.now(UTC)
        trade.exit_reason = reason

    def _cancel_trade(self, trade: SimulatedTrade, reason: str) -> None:
        trade.status = "cancelled"
        trade.closed_at = datetime.now(UTC)
        trade.exit_reason = reason
        trade.unrealized_pnl_usdt = 0
        trade.pnl_usdt = 0
        trade.remaining_quantity = 0
        trade.remaining_notional_usdt = 0
        trade.remaining_size_pct = 0

    def _charge_fee(self, trade: SimulatedTrade, notional_usdt: float) -> None:
        if notional_usdt <= 0:
            return
        trade.fees_paid_usdt = round(trade.fees_paid_usdt + notional_usdt * self.settings.simulation_fee_rate, 6)

    @staticmethod
    def _has_security_exit(snapshot: MarketSnapshot) -> bool:
        return (
            snapshot.onchain_honeypot
            or snapshot.onchain_is_safe_buy is False
            or str(snapshot.onchain_risk_level).upper() == "CRITICAL"
        )

    @staticmethod
    def _price_reached(direction: str, price: float, target: float) -> bool:
        if direction == "long":
            return price >= target
        return price <= target

    @staticmethod
    def _stop_triggered(trade: SimulatedTrade, price: float) -> bool:
        if trade.direction == "long":
            return price <= trade.current_stop_loss
        return price >= trade.current_stop_loss

    @staticmethod
    def _profit_lock_active(trade: SimulatedTrade) -> bool:
        if trade.direction == "long":
            return trade.current_stop_loss > trade.entry
        return trade.current_stop_loss < trade.entry

    def _stop_exit_reason(self, trade: SimulatedTrade) -> str:
        if self._profit_lock_active(trade):
            if trade.trail_active:
                return "take profit lock retraced at tp3"
            if trade.tp2_hit:
                return "take profit lock retraced at tp2"
            if trade.tp1_hit:
                return "take profit lock retraced at tp1"
        return "stop loss or trailing stop hit"

    def _target_trailing_stop(self, trade: SimulatedTrade, snapshot: MarketSnapshot) -> float:
        atr = snapshot.atr
        if atr is None or atr <= 0:
            return trade.take_profit
        distance = atr * self.settings.target_trailing_atr_multiplier
        if trade.direction == "long":
            highest = trade.max_price_seen or snapshot.price
            return max(trade.take_profit, highest - distance)
        lowest = trade.min_price_seen or snapshot.price
        return min(trade.take_profit, lowest + distance)

    @staticmethod
    def _better_stop(direction: str, current_stop: float, candidate_stop: float) -> float:
        if direction == "long":
            return max(current_stop, candidate_stop)
        return min(current_stop, candidate_stop)

    @staticmethod
    def _offset_price(entry: float, direction: str, distance: float) -> float:
        if direction == "long":
            return entry + distance
        return entry - distance

    @staticmethod
    def _pnl_for_fraction(direction: str, entry: float, exit_price: float, notional_usdt: float) -> float:
        if entry == 0:
            return 0
        move_pct = (exit_price - entry) / entry
        if direction == "short":
            move_pct *= -1
        return round(notional_usdt * move_pct, 6)

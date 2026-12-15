from collections import Counter

from app.ai.analyst import RuleBasedAnalyst
from app.ai.scorer import SignalScorer
from app.ai.validators import normalize_analysis
from app.config import Settings, get_settings
from app.core.risk_manager import RiskManager
from app.data.schema import Candidate, CandidateDiagnostic, MarketSnapshot, StrategyMatchDiagnostic, TradeSignal
from app.knowledge.distiller import StrategyCard
from app.knowledge.strategy_store import StrategyStore
from app.strategy.base import Strategy
from app.strategy.breakout import BreakoutStrategy
from app.strategy.breakout_retest_confirmation import BreakoutRetestConfirmationStrategy
from app.strategy.htf_trend_pullback_reclaim import HtfTrendPullbackReclaimStrategy
from app.strategy.momentum import MomentumStrategy
from app.strategy.pullback import PullbackStrategy
from app.strategy.sentiment import SentimentStrategy


RECOGNIZED_MARKET_STATES = {
    "trend_or_acceleration",
    "uptrend_pullback",
    "downtrend_retest",
    "transition",
    "range_or_chop",
}
AGGRESSIVE_STRATEGY_NAME = "core_aggressive_theme_breakout"


class SignalEngine:
    def __init__(
        self,
        settings: Settings | None = None,
        analyst: RuleBasedAnalyst | None = None,
        scorer: SignalScorer | None = None,
        risk_manager: RiskManager | None = None,
        strategies: list[Strategy] | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.analyst = analyst or RuleBasedAnalyst()
        self.scorer = scorer or SignalScorer()
        self.risk_manager = risk_manager or RiskManager(self.settings)
        self.strategy_store = StrategyStore()
        self._scan_cards: list[StrategyCard] | None = None
        self.strategies = strategies or [
            BreakoutStrategy(),
            BreakoutRetestConfirmationStrategy(),
            MomentumStrategy(),
            PullbackStrategy(),
            HtfTrendPullbackReclaimStrategy(),
            SentimentStrategy(),
        ]

    def generate_signals(
        self,
        candidates: list[Candidate],
        open_positions: int = 0,
        realized_pnl_today: float = 0,
        strategy_tier_mode: str = "all",
        active_trades=None,
        recent_closed_trades=None,
        diagnostics_out: list[CandidateDiagnostic] | None = None,
    ) -> list[TradeSignal]:
        ranked = self.diagnose_candidates(
            candidates,
            open_positions=open_positions,
            realized_pnl_today=realized_pnl_today,
            strategy_tier_mode=strategy_tier_mode,
            active_trades=active_trades,
            recent_closed_trades=recent_closed_trades,
        )
        if diagnostics_out is not None:
            diagnostics_out.extend(ranked)
        return [item.signal for item in ranked if item.signal is not None]

    def diagnose_candidates(
        self,
        candidates: list[Candidate],
        open_positions: int = 0,
        realized_pnl_today: float = 0,
        strategy_tier_mode: str = "all",
        active_trades=None,
        recent_closed_trades=None,
    ) -> list[CandidateDiagnostic]:
        # Use one consistent version of each card throughout the scan.
        self._scan_cards = self.strategy_store.list_cards() if candidates else []
        try:
            diagnostics = [
                self._evaluate_candidate(
                    candidate,
                    open_positions=open_positions,
                    realized_pnl_today=realized_pnl_today,
                    strategy_tier_mode=strategy_tier_mode,
                    active_trades=active_trades,
                    recent_closed_trades=recent_closed_trades,
                )
                for candidate in candidates
            ]
        finally:
            self._scan_cards = None
        diagnostics.sort(key=lambda item: (
            not item.tradeable,
            -(item.signal.score if item.signal else item.hard_score),
            -item.hard_score,
            item.symbol,
        ))
        # Reserve slots only after scoring. Execution still rechecks current exposure.
        available = max(0, self.settings.max_open_positions - open_positions)
        selected: set[str] = set()
        active = [trade for trade in active_trades or [] if trade.is_active]
        directions = Counter(trade.direction for trade in active)
        structures = Counter(trade.structure for trade in active)
        for item in diagnostics:
            if item.signal is None:
                continue
            direction = item.signal.direction.value
            structure = item.signal.structure.value
            if item.symbol in selected:
                item.reasons.append("higher-ranked signal selected for this symbol")
            elif len(selected) >= available:
                item.reasons.append("remaining positions reserved for higher-ranked signals")
            elif directions[direction] >= self.settings.max_same_direction_positions:
                item.reasons.append("same-direction slots reserved for higher-ranked signals")
            elif structures[structure] >= self.settings.max_same_structure_positions:
                item.reasons.append("same-structure slots reserved for higher-ranked signals")
            else:
                selected.add(item.symbol)
                directions[direction] += 1
                structures[structure] += 1
                continue
            item.tradeable = False
            item.signal = None
            item.rejection_reason = item.reasons[-1]
        return sorted(diagnostics, key=lambda item: not item.tradeable)

    def _evaluate_candidate(
        self,
        candidate: Candidate,
        *,
        open_positions: int,
        realized_pnl_today: float,
        strategy_tier_mode: str,
        active_trades=None,
        recent_closed_trades=None,
    ) -> CandidateDiagnostic:
        candidate = candidate.model_copy(deep=True)
        self._apply_strategy_scores(candidate)
        self._apply_framework_scores(candidate)
        before_cards = len(candidate.reasons)
        strategy_matches = self._apply_kol_cards(candidate, strategy_tier_mode=strategy_tier_mode)
        card_reasons = candidate.reasons[before_cards:]
        analysis = normalize_analysis(self.analyst.analyze(candidate))
        risk = self.risk_manager.evaluate(
            candidate,
            analysis,
            open_positions=open_positions,
            realized_pnl_today=realized_pnl_today,
            active_trades=active_trades,
            recent_closed_trades=recent_closed_trades,
        )
        signal = None
        rejection_reason = risk.reasons[0] if not risk.allowed and risk.reasons else None
        if self.settings.require_strategy_card_match and not strategy_matches and card_reasons:
            rejection_reason = card_reasons[0]
        if risk.allowed and analysis.entry and analysis.stop_loss and analysis.take_profit:
            score = self.scorer.score(candidate, analysis)
            quality_gate_reasons = self._quality_gate_reasons(candidate, analysis, strategy_matches, score)
            if quality_gate_reasons:
                candidate.reasons.extend(quality_gate_reasons)
                rejection_reason = rejection_reason or quality_gate_reasons[0]
            else:
                signal = TradeSignal(
                    symbol=analysis.symbol,
                    direction=analysis.direction,
                    confidence=analysis.confidence,
                    rr=analysis.rr,
                    score=score,
                    entry=analysis.entry,
                    stop_loss=analysis.stop_loss,
                    take_profit=analysis.take_profit,
                    structure=analysis.structure,
                    reasons=analysis.reason + risk.reasons,
                    management_plan=analysis.management_plan,
                    primary_strategy_name=strategy_matches[0].name if strategy_matches else None,
                    matched_strategy_names=[match.name for match in strategy_matches],
                )
        return CandidateDiagnostic(
            symbol=candidate.snapshot.symbol,
            snapshot=candidate.snapshot,
            hard_score=candidate.hard_score,
            tags=list(dict.fromkeys(candidate.tags)),
            reasons=candidate.reasons,
            analysis=analysis,
            risk=risk,
            tradeable=signal is not None,
            rejection_reason=rejection_reason if signal is None else None,
            signal=signal,
            strategy_tier_mode=strategy_tier_mode,
            strategy_matches=strategy_matches,
        )

    def _quality_gate_reasons(
        self,
        candidate: Candidate,
        analysis,
        strategy_matches: list[StrategyMatchDiagnostic],
        score: float,
    ) -> list[str]:
        reasons: list[str] = []
        structure = analysis.structure.value
        primary_strategy = strategy_matches[0].name if strategy_matches else None

        if self.settings.block_momentum_signals and structure == "momentum":
            reasons.append("momentum setups are blocked while recent win rate is weak")

        if not strategy_matches:
            if self.settings.require_strategy_card_match:
                reasons.append("setup must match an active strategy card before opening a trade")
            if score < self.settings.min_unattributed_signal_score:
                reasons.append("unattributed setup score is below the stricter threshold")
            if structure != "pullback":
                reasons.append("unattributed setup must be a pullback to reduce low-quality entries")

        if primary_strategy == AGGRESSIVE_STRATEGY_NAME:
            if structure != "breakout":
                reasons.append("aggressive strategy is limited to strong breakout setups")
            if structure == "momentum":
                reasons.append("aggressive momentum setups are blocked while recent win rate is weak")
            if structure == "breakout":
                snapshot = candidate.snapshot
                if score < self.settings.aggressive_breakout_min_score:
                    reasons.append("aggressive breakout score is below the stricter threshold")
                if snapshot.market_regime != "trend_or_acceleration":
                    reasons.append("aggressive breakout needs a trend or acceleration regime")
                if snapshot.relative_strength_score < self.settings.aggressive_breakout_min_relative_strength_score:
                    reasons.append("aggressive breakout needs stronger relative strength")
                if snapshot.follow_through_score < self.settings.aggressive_breakout_min_follow_through_score:
                    reasons.append("aggressive breakout needs stronger follow-through")
                if (snapshot.breakout_acceptance_score or 0.0) < self.settings.aggressive_breakout_min_acceptance_score:
                    reasons.append("aggressive breakout needs stronger acceptance")
                if (snapshot.expansion_volume_ratio or 0.0) < self.settings.aggressive_breakout_min_relative_volume_ratio:
                    reasons.append("aggressive breakout needs stronger relative volume")

        return reasons

    def _apply_strategy_scores(self, candidate: Candidate) -> None:
        points = 0.0
        for strategy in self.strategies:
            score, reasons = strategy.score(candidate)
            if score:
                points += score
                candidate.tags.append(strategy.name)
                candidate.reasons.extend(reasons)
        candidate.hard_score = self._add_evidence(candidate.hard_score, points)

    @staticmethod
    def _add_evidence(base: float, points: float) -> float:
        # Positive evidence fills a fraction of the remaining headroom; penalties stay absolute.
        if points <= 0:
            return max(0.0, base + points)
        return round(base + (100 - base) * points / (100 + points), 3)

    def _apply_framework_scores(self, candidate: Candidate) -> None:
        snapshot = candidate.snapshot
        bonus = 0.0

        if snapshot.market_regime == "trend_or_acceleration":
            bonus += 10
            candidate.tags.append("regime:trend")
            candidate.reasons.append("market regime favors continuation")
        elif snapshot.market_regime == "uptrend_pullback":
            bonus += 8
            candidate.tags.append("regime:pullback")
            candidate.reasons.append("market regime favors cleaner pullback entries")
        elif snapshot.market_regime == "downtrend_retest":
            bonus += 8
            candidate.tags.append("regime:retest")
            candidate.reasons.append("market regime favors cleaner bearish retest entries")
        elif snapshot.market_regime == "transition":
            bonus -= 6
            candidate.reasons.append("market regime is transitional and less clean")
        elif snapshot.market_regime == "range_or_chop":
            bonus -= 20
            candidate.tags.append("range_or_chop")
            candidate.reasons.append("market regime looks like late chop")

        direction = RuleBasedAnalyst._infer_direction(snapshot, RuleBasedAnalyst._infer_structure(candidate))
        is_short = direction.value == "short"
        leadership = snapshot.relative_weakness_score if is_short else snapshot.relative_strength_score
        leadership_threshold = self.settings.min_relative_weakness_score if is_short else self.settings.min_relative_strength_score
        if leadership >= leadership_threshold:
            bonus += 10
            candidate.tags.append("relative_weakness_leader" if is_short else "relative_strength_leader")
            candidate.reasons.append("directional leadership is above baseline")
        elif leadership <= 0.35:
            bonus -= 8
            candidate.reasons.append("directional leadership is weak")

        if snapshot.follow_through_score >= self.settings.min_follow_through_score:
            bonus += 8
            candidate.tags.append("follow_through_good")
            candidate.reasons.append("follow-through quality supports expansion")
        elif "breakout" in candidate.tags or "momentum" in candidate.tags:
            bonus -= 12
            candidate.tags.append("failed_follow_through")
            candidate.reasons.append("breakout-style setup lacks follow-through quality")

        if snapshot.retest_quality_score >= self.settings.min_retest_quality_score:
            bonus += 7
            candidate.tags.append("good_retest")
            candidate.reasons.append("retest quality looks constructive")

        if snapshot.reversal_stage == "first_reversal":
            bonus += 6
            candidate.tags.append("first_reversal")
            candidate.reasons.append("setup still behaves like a first reversal")
        elif snapshot.reversal_stage == "late_reversal":
            bonus -= 12
            candidate.reasons.append("setup looks late in the reversal sequence")

        candidate.hard_score = self._add_evidence(candidate.hard_score, bonus)

    def _apply_kol_cards(
        self,
        candidate: Candidate,
        strategy_tier_mode: str = "all",
    ) -> list[StrategyMatchDiagnostic]:
        cards = self._scan_cards if self._scan_cards is not None else self.strategy_store.list_cards()
        if not cards:
            return []

        matches: list[tuple[StrategyCard, StrategyMatchDiagnostic]] = []
        card_allowlist = set(self.settings.signal_strategy_card_allowlist)
        for card in cards:
            if card_allowlist and card.name not in card_allowlist:
                continue
            if "simulation-only" in card.tags and (
                not self.settings.use_simulation
                or self.settings.live_trading_enabled
                or self.settings.live_force_immediate_entry_for_testing
                or card.name not in card_allowlist
            ):
                continue
            if not card.matches(candidate.snapshot):
                continue
            card_tier = getattr(card, "strategy_tier", "watchlist")
            if not self._is_tier_enabled(card_tier, strategy_tier_mode):
                continue
            if not self._card_market_state_matches(card, candidate.snapshot):
                if card_allowlist:
                    candidate.reasons.append(f"{card.name} does not support this market regime")
                continue
            invalidation = self._card_invalidation(card, candidate.snapshot)
            if invalidation:
                candidate.reasons.append(f"{card.name} invalidated: {invalidation}")
                continue
            tier_multiplier = self._strategy_tier_multiplier(card_tier)
            card_bonus = max(card.confidence_bias * 20, 0)
            contribution_notes: list[str] = []
            symbol_match = candidate.snapshot.symbol in card.preferred_symbols
            if symbol_match:
                card_bonus += 8
                contribution_notes.append("preferred symbol matched")
            if card.market == "bullish" and candidate.snapshot.price_change_pct_24h >= 0:
                card_bonus += 4
                contribution_notes.append("bullish market bias aligned")
            if card.market == "bearish" and candidate.snapshot.price_change_pct_24h < 0:
                card_bonus += 4
                contribution_notes.append("bearish market bias aligned")
            if candidate.snapshot.market_regime in card.preferred_market_states:
                card_bonus += 4
                contribution_notes.append("preferred market regime aligned")
            entry_bonus, satisfied_count = self._entry_condition_bonus(card, candidate, contribution_notes)
            if entry_bonus is None:
                continue
            card_bonus += entry_bonus
            if "confluence_gate_passed" in card.entry_conditions and satisfied_count < 3:
                candidate.reasons.append(f"{card.name} needs stronger multi-factor confluence before entry")
                continue
            if len(card.entry_conditions) >= 2:
                card_bonus += 2
                contribution_notes.append("multi-condition setup bonus")
            tier_score_bonus = min(max(getattr(card, "tier_score", 0.0), 0.0) * self.settings.tier_score_bonus_scale, 10.0)
            weighted_bonus = max(card_bonus, 0) * tier_multiplier + min(card_bonus, 0)
            weighted_bonus += tier_score_bonus
            matches.append((
                card,
                StrategyMatchDiagnostic(
                    name=card.name,
                    tier=card_tier,
                    tier_score=getattr(card, "tier_score", 0.0),
                    applied_bonus=weighted_bonus,
                    weight_multiplier=tier_multiplier,
                    symbol_match=symbol_match,
                    notes=contribution_notes[:4],
                )
            ))
            if card_tier == "core":
                candidate.reasons.append(f"{card.name} is in the core strategy pool")
            elif card_tier == "watchlist":
                candidate.reasons.append(f"{card.name} is still watchlist-grade and only adds light confirmation")
            candidate.reasons.extend(card.risk_notes[:2])

        if not matches:
            return []
        matches.sort(key=lambda pair: pair[1].applied_bonus, reverse=True)
        primary, best = matches[0]
        candidate.tags.extend(f"kol:{card.name}" for card, _ in matches[:3])
        candidate.tags.extend(f"strategy-tier:{card.strategy_tier}" for card, _ in matches[:2])
        if "confirmed_channel_break" in primary.entry_conditions:
            candidate.tags.append("confirmed_channel_break")
        previous = candidate.hard_score
        candidate.hard_score = self._add_evidence(previous, best.applied_bonus)
        best.applied_bonus = round(candidate.hard_score - previous, 3)
        for _, match in matches[1:]:
            match.applied_bonus = 0.0
        return [match for _, match in matches]

    def _strategy_tier_multiplier(self, tier: str) -> float:
        if tier == "core":
            return self.settings.core_strategy_bonus_multiplier
        if tier == "candidate":
            return self.settings.candidate_strategy_bonus_multiplier
        return self.settings.watchlist_strategy_bonus_multiplier

    @staticmethod
    def _is_tier_enabled(tier: str, strategy_tier_mode: str) -> bool:
        if strategy_tier_mode == "core-only":
            return tier == "core"
        if strategy_tier_mode == "candidate-only":
            return tier == "candidate"
        if strategy_tier_mode == "core+candidate":
            return tier in {"core", "candidate"}
        return True

    @staticmethod
    def _card_market_state_matches(card: StrategyCard, snapshot: MarketSnapshot) -> bool:
        preferred_regimes = [state for state in card.preferred_market_states if state in RECOGNIZED_MARKET_STATES]
        if not preferred_regimes:
            return True
        return snapshot.market_regime in preferred_regimes

    def _entry_condition_bonus(
        self,
        card: StrategyCard,
        candidate: Candidate,
        contribution_notes: list[str],
    ) -> tuple[float | None, int]:
        snapshot = candidate.snapshot
        card_bonus = 0.0
        satisfied_count = 0

        for condition in card.entry_conditions:
            if condition == "confirmed_channel_break":
                if not snapshot.breakout_volume_ratio or not snapshot.breakout_acceptance_score:
                    candidate.reasons.append(f"{card.name} needs a confirmed channel break with volume")
                    return None, satisfied_count
                contribution_notes.append("outside close and channel hold confirmed")
            elif condition == "breakout":
                acceptance = snapshot.breakout_acceptance_score or 0.0
                if not (0 < acceptance <= 1 and acceptance >= self.settings.min_breakout_acceptance_score):
                    candidate.reasons.append(f"{card.name} expects cleaner breakout acceptance")
                    return None, satisfied_count
                card_bonus += 5
                satisfied_count += 1
                contribution_notes.append("breakout acceptance satisfied")
            elif condition == "volume_expansion":
                volume = snapshot.expansion_volume_ratio if "breakout" in card.entry_conditions else snapshot.relative_volume_ratio
                if not (volume or 0.0) >= max(1.0, self.settings.min_relative_volume_ratio):
                    candidate.reasons.append(f"{card.name} expects stronger relative volume")
                    return None, satisfied_count
                card_bonus += 4
                satisfied_count += 1
                contribution_notes.append("relative volume expansion confirmed")
            elif condition == "oi_rising":
                if snapshot.oi is not None and snapshot.oi > 0:
                    card_bonus += 2
                    satisfied_count += 1
                    contribution_notes.append("open interest participation is present")
            elif condition == "pullback_confirmation":
                if snapshot.retest_quality_score < self.settings.min_retest_quality_score:
                    candidate.reasons.append(f"{card.name} expects a cleaner retest before entry")
                    return None, satisfied_count
                card_bonus += 5
                satisfied_count += 1
                contribution_notes.append("pullback confirmation satisfied")
            elif condition in {"first_reversal_only", "first_retest_only"}:
                if snapshot.reversal_stage != "first_reversal":
                    candidate.reasons.append(f"{card.name} only allows first-retest structures")
                    return None, satisfied_count
                card_bonus += 6
                satisfied_count += 1
                contribution_notes.append("first retest condition satisfied")
            elif condition in {"relative_strength_leader", "leader_in_sector"}:
                if snapshot.relative_strength_score < self.settings.min_relative_strength_score:
                    candidate.reasons.append(f"{card.name} expects clearer relative strength leadership")
                    return None, satisfied_count
                card_bonus += 6
                satisfied_count += 1
                contribution_notes.append("relative strength leadership confirmed")
            elif condition == "relative_weakness_leader":
                if snapshot.relative_weakness_score < self.settings.min_relative_weakness_score:
                    candidate.reasons.append(f"{card.name} expects clearer relative weakness leadership")
                    return None, satisfied_count
                card_bonus += 6
                satisfied_count += 1
                contribution_notes.append("relative weakness leadership confirmed")
            elif condition == "cross_sectional_momentum_leader":
                if (
                    snapshot.cross_sectional_momentum_percentile < self.settings.min_cross_sectional_leader_percentile
                    or snapshot.btc_relative_return_pct < self.settings.min_btc_relative_momentum_pct
                ):
                    candidate.reasons.append(f"{card.name} requires a top-quintile liquid-universe leader that beats BTC")
                    return None, satisfied_count
                card_bonus += 5
                satisfied_count += 1
                contribution_notes.append("cross-sectional leadership and BTC-relative momentum confirmed")
            elif condition == "cross_sectional_momentum_laggard":
                if (
                    snapshot.cross_sectional_momentum_percentile > self.settings.max_cross_sectional_laggard_percentile
                    or snapshot.btc_relative_return_pct > -self.settings.min_btc_relative_momentum_pct
                ):
                    candidate.reasons.append(f"{card.name} requires a bottom-quintile liquid-universe laggard that trails BTC")
                    return None, satisfied_count
                card_bonus += 5
                satisfied_count += 1
                contribution_notes.append("cross-sectional weakness and BTC-relative underperformance confirmed")
            elif condition == "market_breadth_supportive":
                if snapshot.market_breadth_score < self.settings.min_long_market_breadth:
                    candidate.reasons.append(f"{card.name} requires positive breadth across the liquid universe")
                    return None, satisfied_count
                card_bonus += 4
                satisfied_count += 1
                contribution_notes.append("liquid-universe breadth supports the long setup")
            elif condition == "market_breadth_bearish":
                if snapshot.market_breadth_score > self.settings.max_short_market_breadth:
                    candidate.reasons.append(f"{card.name} requires negative breadth across the liquid universe")
                    return None, satisfied_count
                card_bonus += 4
                satisfied_count += 1
                contribution_notes.append("liquid-universe breadth supports the short setup")
            elif condition == "risk_adjusted_trend_aligned":
                if snapshot.risk_adjusted_trend_score < self.settings.min_risk_adjusted_trend_score:
                    candidate.reasons.append(f"{card.name} requires positive risk-adjusted trend across 6h, 24h, and 3d")
                    return None, satisfied_count
                card_bonus += 5
                satisfied_count += 1
                contribution_notes.append("multi-horizon risk-adjusted uptrend confirmed")
            elif condition == "risk_adjusted_downtrend_aligned":
                if snapshot.risk_adjusted_trend_score > -self.settings.min_risk_adjusted_trend_score:
                    candidate.reasons.append(f"{card.name} requires negative risk-adjusted trend across 6h, 24h, and 3d")
                    return None, satisfied_count
                card_bonus += 5
                satisfied_count += 1
                contribution_notes.append("multi-horizon risk-adjusted downtrend confirmed")
            elif condition == "volatility_regime_normal":
                if snapshot.atr_pct is None or snapshot.atr_pct > self.settings.max_intraday_atr_pct:
                    candidate.reasons.append(f"{card.name} rejects missing or extreme intraday volatility")
                    return None, satisfied_count
                card_bonus += 3
                satisfied_count += 1
                contribution_notes.append("intraday volatility remains inside the strategy risk regime")
            elif condition in {"sector_or_narrative_leadership_confirmed", "sector_strength_confirmed"}:
                if snapshot.sector_strength_score < self.settings.min_relative_strength_score:
                    candidate.reasons.append(f"{card.name} expects stronger sector leadership")
                    return None, satisfied_count
                card_bonus += 4
                satisfied_count += 1
                contribution_notes.append("sector leadership confirmed")
            elif condition == "btc_backdrop_supportive":
                if snapshot.btc_trend not in {"up", "flat"}:
                    candidate.reasons.append(f"{card.name} requires a supportive BTC backdrop")
                    return None, satisfied_count
                card_bonus += 4
                satisfied_count += 1
                contribution_notes.append("BTC backdrop is supportive")
            elif condition == "btc_backdrop_bearish":
                if snapshot.btc_trend not in {"down", "flat"}:
                    candidate.reasons.append(f"{card.name} requires a bearish or neutral BTC backdrop")
                    return None, satisfied_count
                card_bonus += 4
                satisfied_count += 1
                contribution_notes.append("BTC backdrop supports the short setup")
            elif condition == "htf_trend_aligned":
                min_bias = max(self.settings.min_htf_trend_bias, 0.25)
                if snapshot.htf_trend_bias is None or snapshot.htf_trend_bias < min_bias:
                    candidate.reasons.append(f"{card.name} requires a confirmed higher-timeframe uptrend")
                    return None, satisfied_count
                card_bonus += 6
                satisfied_count += 1
                contribution_notes.append("higher-timeframe uptrend confirmed")
            elif condition == "htf_downtrend_aligned":
                min_bias = max(self.settings.min_htf_trend_bias, 0.25)
                if snapshot.htf_trend_bias is None or snapshot.htf_trend_bias > -min_bias:
                    candidate.reasons.append(f"{card.name} requires a confirmed higher-timeframe downtrend")
                    return None, satisfied_count
                card_bonus += 6
                satisfied_count += 1
                contribution_notes.append("higher-timeframe downtrend confirmed")
            elif condition == "breakout_retest_near_trigger":
                distance = snapshot.distance_from_breakout_level_atr
                max_distance = min(self.settings.max_distance_from_breakout_level_atr, 0.8)
                if distance is None or distance > max_distance:
                    candidate.reasons.append(f"{card.name} requires entry near the breakout retest")
                    return None, satisfied_count
                card_bonus += 5
                satisfied_count += 1
                contribution_notes.append("entry remains near the breakout trigger")
            elif condition == "near_value_zone":
                distance = snapshot.distance_from_vwap_atr
                max_distance = min(self.settings.max_distance_from_vwap_atr, 0.75)
                if distance is None or distance > max_distance:
                    candidate.reasons.append(f"{card.name} rejects entries extended away from VWAP")
                    return None, satisfied_count
                card_bonus += 4
                satisfied_count += 1
                contribution_notes.append("entry remains close to VWAP")
            elif condition == "confirmed_follow_through":
                min_follow_through = max(self.settings.min_follow_through_score, 0.6)
                if snapshot.follow_through_score < min_follow_through:
                    candidate.reasons.append(f"{card.name} requires stronger post-trigger follow-through")
                    return None, satisfied_count
                card_bonus += 5
                satisfied_count += 1
                contribution_notes.append("post-trigger follow-through confirmed")
            elif condition == "wyckoff_effort_result_healthy":
                if not snapshot.wyckoff_effort_result_healthy:
                    candidate.reasons.append(f"{card.name} rejects high-volume moves without directional progress")
                    return None, satisfied_count
                card_bonus += 1 + min(snapshot.wyckoff_confirmation_score, 1.0) * 5
                satisfied_count += 1
                contribution_notes.append(
                    f"effort/result is healthy; Wyckoff confirmation {snapshot.wyckoff_confirmation_score:.2f}"
                )
            elif condition == "funding_not_overheated":
                if snapshot.funding_rate is not None and abs(snapshot.funding_rate) > 0.003:
                    candidate.reasons.append(f"{card.name} rejects overheated funding")
                    return None, satisfied_count
                card_bonus += 3
                satisfied_count += 1
                contribution_notes.append("funding is not overheated")
            elif condition in {"smart_money_signal_cluster", "smart_money_accumulation_signal"}:
                if not self._has_smart_money_confirmation(snapshot):
                    candidate.reasons.append(f"{card.name} expects stronger smart-money confirmation")
                    return None, satisfied_count
                card_bonus += 5
                satisfied_count += 1
                contribution_notes.append("smart-money confirmation is present")

        return card_bonus, satisfied_count

    def _card_invalidation(self, card: StrategyCard, snapshot: MarketSnapshot) -> str | None:
        for condition in card.invalidation_conditions:
            if condition in {
                "failed_follow_through_after_retest",
                "failed_follow_through_after_breakout",
                "follow_through_absent_after_entry",
            } and snapshot.follow_through_score < self.settings.min_follow_through_score:
                return condition
            if condition == "failed_retest" and snapshot.retest_quality_score < self.settings.min_retest_quality_score:
                return condition
            if condition == "range_or_chop" and snapshot.market_regime == "range_or_chop":
                return condition
            if condition == "liquidity_deteriorates" and snapshot.quote_volume_24h < self.settings.min_volume_usdt:
                return condition
            if condition == "single_source_only" and not self._has_smart_money_confirmation(snapshot):
                return condition
            if condition == "second_or_third_retest" and snapshot.reversal_stage not in {"first_reversal", "trend"}:
                return condition
        return None

    def _has_smart_money_confirmation(self, snapshot: MarketSnapshot) -> bool:
        return (
            snapshot.onchain_signal_score >= self.settings.min_onchain_signal_score
            and snapshot.onchain_wallet_count >= 2
        )

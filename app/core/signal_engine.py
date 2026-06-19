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


PRIORITY_STRATEGY_NAMES = {"core_confluence_pullback_breakout"}
NON_PRIORITY_SCORE_PENALTY = 2.0
RECOGNIZED_MARKET_STATES = {"trend_or_acceleration", "uptrend_pullback", "transition", "range_or_chop"}
AGGRESSIVE_STRATEGY_NAME = "core_aggressive_theme_breakout"
CONFLUENCE_STRATEGY_NAME = "core_confluence_pullback_breakout"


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
    ) -> list[TradeSignal]:
        best_signal_by_symbol: dict[str, TradeSignal] = {}
        for candidate in candidates:
            self._apply_strategy_scores(candidate)
            self._apply_framework_scores(candidate)
            strategy_matches = self._apply_kol_cards(candidate, strategy_tier_mode=strategy_tier_mode)
            analysis = normalize_analysis(self.analyst.analyze(candidate))
            risk = self.risk_manager.evaluate(
                candidate,
                analysis,
                open_positions=open_positions + len(best_signal_by_symbol),
                realized_pnl_today=realized_pnl_today,
                active_trades=active_trades,
                recent_closed_trades=recent_closed_trades,
            )
            if not risk.allowed or not analysis.entry or not analysis.stop_loss or not analysis.take_profit:
                continue
            score = self._priority_adjusted_score(
                self.scorer.score(candidate, analysis),
                strategy_matches,
            )
            quality_gate_reasons = self._quality_gate_reasons(candidate, analysis, strategy_matches, score)
            if quality_gate_reasons:
                candidate.reasons.extend(quality_gate_reasons)
                continue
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
            existing = best_signal_by_symbol.get(signal.symbol)
            if existing is None or signal.score > existing.score:
                best_signal_by_symbol[signal.symbol] = signal
        return sorted(best_signal_by_symbol.values(), key=self._signal_sort_key, reverse=True)

    def diagnose_candidates(
        self,
        candidates: list[Candidate],
        open_positions: int = 0,
        realized_pnl_today: float = 0,
        strategy_tier_mode: str = "all",
    ) -> list[CandidateDiagnostic]:
        diagnostics: list[CandidateDiagnostic] = []
        accepted_count = 0
        for candidate in candidates:
            self._apply_strategy_scores(candidate)
            self._apply_framework_scores(candidate)
            strategy_matches = self._apply_kol_cards(candidate, strategy_tier_mode=strategy_tier_mode)
            analysis = normalize_analysis(self.analyst.analyze(candidate))
            risk = self.risk_manager.evaluate(
                candidate,
                analysis,
                open_positions=open_positions + accepted_count,
                realized_pnl_today=realized_pnl_today,
            )
            signal = None
            if risk.allowed and analysis.entry and analysis.stop_loss and analysis.take_profit:
                score = self._priority_adjusted_score(
                    self.scorer.score(candidate, analysis),
                    strategy_matches,
                )
                quality_gate_reasons = self._quality_gate_reasons(candidate, analysis, strategy_matches, score)
                if quality_gate_reasons:
                    candidate.reasons.extend(quality_gate_reasons)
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
                    accepted_count += 1
            diagnostics.append(
                CandidateDiagnostic(
                    symbol=candidate.snapshot.symbol,
                    snapshot=candidate.snapshot,
                    hard_score=candidate.hard_score,
                    tags=list(dict.fromkeys(candidate.tags)),
                    reasons=candidate.reasons,
                    analysis=analysis,
                    risk=risk,
                    tradeable=signal is not None,
                    signal=signal,
                    strategy_tier_mode=strategy_tier_mode,
                    strategy_matches=strategy_matches,
                )
            )
        return sorted(
            diagnostics,
            key=lambda item: (
                1 if item.tradeable else 0,
                item.signal.score if item.signal else item.hard_score,
                item.hard_score,
            ),
            reverse=True,
        )

    @staticmethod
    def _has_priority_strategy(strategy_matches: list[StrategyMatchDiagnostic]) -> bool:
        return bool(strategy_matches and strategy_matches[0].name in PRIORITY_STRATEGY_NAMES)

    def _priority_adjusted_score(
        self,
        score: float,
        strategy_matches: list[StrategyMatchDiagnostic],
    ) -> float:
        if self._has_priority_strategy(strategy_matches):
            return round(min(score + self.settings.priority_strategy_score_bonus, 100), 2)
        return round(max(score - NON_PRIORITY_SCORE_PENALTY, 0), 2)

    @staticmethod
    def _signal_sort_key(signal: TradeSignal) -> tuple[int, float]:
        priority = int(signal.primary_strategy_name in PRIORITY_STRATEGY_NAMES)
        return priority, signal.score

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
                if analysis.direction.value == "short" and not self.settings.aggressive_breakout_allow_short:
                    reasons.append("aggressive short breakouts are paused while recent results are weak")
                if analysis.direction.value == "short" and self.settings.aggressive_breakout_allow_short:
                    if self.settings.aggressive_breakout_short_require_btc_down and snapshot.btc_trend != "down":
                        reasons.append("aggressive short breakout needs BTC downside support")
                    if (
                        snapshot.htf_trend_bias is None
                        or snapshot.htf_trend_bias > self.settings.aggressive_breakout_short_max_htf_trend_bias
                    ):
                        reasons.append("aggressive short breakout needs stronger higher-timeframe downside")
                if snapshot.market_regime != "trend_or_acceleration":
                    reasons.append("aggressive breakout needs a trend or acceleration regime")
                if snapshot.relative_strength_score < self.settings.aggressive_breakout_min_relative_strength_score:
                    reasons.append("aggressive breakout needs stronger relative strength")
                if snapshot.follow_through_score < self.settings.aggressive_breakout_min_follow_through_score:
                    reasons.append("aggressive breakout needs stronger follow-through")
                if (snapshot.breakout_acceptance_score or 0.0) < self.settings.aggressive_breakout_min_acceptance_score:
                    reasons.append("aggressive breakout needs stronger acceptance")
                if (snapshot.relative_volume_ratio or 0.0) < self.settings.aggressive_breakout_min_relative_volume_ratio:
                    reasons.append("aggressive breakout needs stronger relative volume")

        if (
            primary_strategy == CONFLUENCE_STRATEGY_NAME
            and structure == "pullback"
            and analysis.direction.value == "long"
        ):
            snapshot = candidate.snapshot
            if snapshot.market_regime != "uptrend_pullback":
                reasons.append("confluence pullback long needs an uptrend pullback regime")
            if self.settings.confluence_pullback_require_btc_up and snapshot.btc_trend != "up":
                reasons.append("confluence pullback long needs BTC trend support")
            if (
                snapshot.htf_trend_bias is None
                or snapshot.htf_trend_bias < self.settings.confluence_pullback_min_htf_trend_bias
            ):
                reasons.append("confluence pullback long needs stronger higher-timeframe trend support")
            if snapshot.retest_quality_score < self.settings.confluence_pullback_min_retest_quality_score:
                reasons.append("confluence pullback long needs a cleaner retest")
            if snapshot.follow_through_score < self.settings.confluence_pullback_min_follow_through_score:
                reasons.append("confluence pullback long needs stronger follow-through")

        return reasons

    def _apply_strategy_scores(self, candidate: Candidate) -> None:
        for strategy in self.strategies:
            score, reasons = strategy.score(candidate)
            if score:
                candidate.hard_score = min(candidate.hard_score + score, 100)
                candidate.tags.append(strategy.name)
                candidate.reasons.extend(reasons)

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
        elif snapshot.market_regime == "transition":
            bonus -= 6
            candidate.reasons.append("market regime is transitional and less clean")
        elif snapshot.market_regime == "range_or_chop":
            bonus -= 20
            candidate.tags.append("range_or_chop")
            candidate.reasons.append("market regime looks like late chop")

        if snapshot.relative_strength_score >= self.settings.min_relative_strength_score:
            bonus += 10
            candidate.tags.append("relative_strength_leader")
            candidate.reasons.append("relative strength is above baseline")
        elif snapshot.relative_strength_score <= 0.35:
            bonus -= 8
            candidate.reasons.append("relative strength is weak")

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

        candidate.hard_score = min(max(candidate.hard_score + bonus, 0), 100)

    def _apply_kol_cards(
        self,
        candidate: Candidate,
        strategy_tier_mode: str = "all",
    ) -> list[StrategyMatchDiagnostic]:
        cards = self.strategy_store.list_cards()
        if not cards:
            return []

        matched_cards: list[tuple[str, str, float]] = []
        strategy_matches: list[StrategyMatchDiagnostic] = []
        bonus = 0.0
        for card in cards:
            if not card.matches(candidate.snapshot):
                continue
            card_tier = getattr(card, "strategy_tier", "watchlist")
            if not self._is_tier_enabled(card_tier, strategy_tier_mode):
                continue
            if not self._card_market_state_matches(card, candidate.snapshot):
                continue
            if self._card_is_invalidated(card, candidate.snapshot):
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
            bonus += weighted_bonus
            matched_cards.append((card.name, card_tier, weighted_bonus))
            strategy_matches.append(
                StrategyMatchDiagnostic(
                    name=card.name,
                    tier=card_tier,
                    tier_score=getattr(card, "tier_score", 0.0),
                    applied_bonus=round(weighted_bonus, 3),
                    weight_multiplier=tier_multiplier,
                    symbol_match=symbol_match,
                    notes=contribution_notes[:4],
                )
            )
            if card_tier == "core":
                candidate.reasons.append(f"{card.name} is in the core strategy pool")
            elif card_tier == "watchlist":
                candidate.reasons.append(f"{card.name} is still watchlist-grade and only adds light confirmation")
            candidate.reasons.extend(card.risk_notes[:2])

        if matched_cards:
            matched_cards.sort(key=lambda item: item[2], reverse=True)
            strategy_matches.sort(key=lambda item: item.applied_bonus, reverse=True)
            candidate.tags.extend([f"kol:{name}" for name, _, _ in matched_cards[:3]])
            candidate.tags.extend([f"strategy-tier:{tier}" for _, tier, _ in matched_cards[:2]])
            candidate.hard_score = min(candidate.hard_score + bonus, 100)
        return strategy_matches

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
            if condition == "breakout":
                if (snapshot.breakout_acceptance_score or 0.0) < self.settings.min_breakout_acceptance_score:
                    candidate.reasons.append(f"{card.name} expects cleaner breakout acceptance")
                    return None, satisfied_count
                card_bonus += 5
                satisfied_count += 1
                contribution_notes.append("breakout acceptance satisfied")
            elif condition == "volume_expansion":
                if (snapshot.relative_volume_ratio or 0.0) < self.settings.min_relative_volume_ratio:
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
            elif condition in {"smart_money_signal_cluster", "smart_money_accumulation_signal"}:
                if not self._has_smart_money_confirmation(snapshot):
                    candidate.reasons.append(f"{card.name} expects stronger smart-money confirmation")
                    return None, satisfied_count
                card_bonus += 5
                satisfied_count += 1
                contribution_notes.append("smart-money confirmation is present")

        return card_bonus, satisfied_count

    def _card_is_invalidated(self, card: StrategyCard, snapshot: MarketSnapshot) -> bool:
        for condition in card.invalidation_conditions:
            if condition in {
                "failed_follow_through_after_retest",
                "failed_follow_through_after_breakout",
                "follow_through_absent_after_entry",
            } and snapshot.follow_through_score < self.settings.min_follow_through_score:
                return True
            if condition == "failed_retest" and snapshot.retest_quality_score < self.settings.min_retest_quality_score:
                return True
            if condition == "range_or_chop" and snapshot.market_regime == "range_or_chop":
                return True
            if condition == "liquidity_deteriorates" and snapshot.quote_volume_24h < self.settings.min_volume_usdt:
                return True
            if condition == "single_source_only" and not self._has_smart_money_confirmation(snapshot):
                return True
            if condition == "second_or_third_retest" and snapshot.reversal_stage not in {"first_reversal", "trend"}:
                return True
        return False

    def _has_smart_money_confirmation(self, snapshot: MarketSnapshot) -> bool:
        return (
            snapshot.onchain_signal_score >= self.settings.min_onchain_signal_score
            and snapshot.onchain_wallet_count >= 2
        )

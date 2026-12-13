import asyncio
from bisect import bisect_left, bisect_right
from collections.abc import Iterable
from datetime import UTC, datetime
from math import isfinite, sqrt
from statistics import median, pstdev

from app.config import Settings, get_settings
from app.data.binance_client import BinanceClient
from app.data.okx_client import OKXClient
from app.data.schema import Candidate, MarketSnapshot


class MarketCollector:
    def __init__(
        self,
        settings: Settings | None = None,
        client: BinanceClient | None = None,
        okx_client: OKXClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.client = client or BinanceClient(
            futures_base_url=self.settings.binance_base_url,
            spot_base_url=self.settings.binance_spot_base_url,
            proxy_url=self.settings.binance_proxy_url,
            proxy_fallback_enabled=self.settings.binance_proxy_fallback_enabled,
        )
        self.okx_client = okx_client or OKXClient(
            signal_snapshot_file=self.settings.onchain_signal_snapshot_file,
            risk_snapshot_file=self.settings.onchain_risk_snapshot_file,
        )

    async def collect_candidates(self) -> list[Candidate]:
        if hasattr(self.client, "session"):
            async with self.client.session() as request_session:
                tickers = list(await self.client.get_24h_tickers(client=request_session))
                btc_trend = self._btc_trend(tickers)
                market_context = self._cross_sectional_market_context(tickers)
                raw_candidates = self._rank_tickers(tickers)
                semaphore = asyncio.Semaphore(max(1, self.settings.snapshot_fetch_concurrency))

                async def build_with_limit(ticker: dict) -> MarketSnapshot:
                    async with semaphore:
                        return await self._build_snapshot(ticker, btc_trend, market_context.get(ticker["symbol"], {}), request_session)

                snapshots = await asyncio.gather(
                    *(build_with_limit(ticker) for ticker in raw_candidates),
                    return_exceptions=True,
                )
        else:
            tickers = list(await self.client.get_24h_tickers())
            btc_trend = self._btc_trend(tickers)
            market_context = self._cross_sectional_market_context(tickers)
            raw_candidates = self._rank_tickers(tickers)
            semaphore = asyncio.Semaphore(max(1, self.settings.snapshot_fetch_concurrency))

            async def build_with_limit(ticker: dict) -> MarketSnapshot:
                async with semaphore:
                    return await self._build_snapshot(ticker, btc_trend, market_context.get(ticker["symbol"], {}))

            snapshots = await asyncio.gather(
                *(build_with_limit(ticker) for ticker in raw_candidates),
                return_exceptions=True,
            )
        candidates = [
            self._score_snapshot(snapshot)
            for snapshot in snapshots
            if isinstance(snapshot, MarketSnapshot)
        ]
        if self.settings.enable_onchain_signal_boost and candidates:
            signal_map = await self.okx_client.get_symbol_signal_map([item.snapshot.symbol for item in candidates])
            candidates = [self._apply_onchain_signal(candidate, signal_map) for candidate in candidates]
            risk_map = await self.okx_client.get_symbol_risk_map([item.snapshot.symbol for item in candidates])
            candidates = [self._apply_onchain_risk(candidate, risk_map) for candidate in candidates]
        return sorted(candidates, key=lambda item: item.hard_score, reverse=True)[
            : self.settings.max_candidates
        ]

    async def collect_symbol_snapshot(self, symbol: str) -> MarketSnapshot | None:
        symbol = symbol.upper()
        if hasattr(self.client, "session"):
            async with self.client.session() as request_session:
                tickers = list(await self.client.get_24h_tickers(client=request_session))
                ticker = self._ticker_for_symbol(tickers, symbol)
                if ticker is None:
                    return None
                market_context = self._cross_sectional_market_context(tickers)
                return await self._build_snapshot(ticker, self._btc_trend(tickers), market_context.get(symbol, {}), request_session)

        tickers = list(await self.client.get_24h_tickers())
        ticker = self._ticker_for_symbol(tickers, symbol)
        if ticker is None:
            return None
        market_context = self._cross_sectional_market_context(tickers)
        return await self._build_snapshot(ticker, self._btc_trend(tickers), market_context.get(symbol, {}))

    def _eligible_tickers(self, tickers: Iterable[dict]) -> list[dict]:
        eligible: list[dict] = []
        for ticker in tickers:
            symbol = str(ticker.get("symbol", ""))
            quote_volume = float(ticker.get("quoteVolume", 0) or 0)
            if not symbol.endswith("USDT") or symbol in self.settings.blacklisted_symbols:
                continue
            if quote_volume < self.settings.min_volume_usdt:
                continue
            eligible.append(ticker)
        return eligible

    def _rank_tickers(self, tickers: Iterable[dict]) -> list[dict]:
        ranked = self._eligible_tickers(tickers)
        return sorted(
            ranked,
            key=lambda item: abs(float(item.get("priceChangePercent", 0) or 0))
            * float(item.get("quoteVolume", 0) or 0),
            reverse=True,
        )[: max(self.settings.max_candidates * self.settings.candidate_buffer_multiplier, self.settings.max_candidates)]

    def _cross_sectional_market_context(self, tickers: Iterable[dict]) -> dict[str, dict[str, float]]:
        eligible = self._eligible_tickers(tickers)
        if not eligible:
            return {}

        changes = {
            str(ticker.get("symbol", "")): float(ticker.get("priceChangePercent", 0) or 0)
            for ticker in eligible
        }
        sorted_changes = sorted(changes.values())
        btc_change = changes.get("BTCUSDT", 0.0)
        breadth = sum(1 for change in changes.values() if change > 0) / len(changes)
        denominator = max(len(sorted_changes) - 1, 1)
        context: dict[str, dict[str, float]] = {}

        for symbol, change in changes.items():
            lower = bisect_left(sorted_changes, change)
            upper = bisect_right(sorted_changes, change)
            average_rank = (lower + upper - 1) / 2
            percentile = 0.5 if len(sorted_changes) == 1 else average_rank / denominator
            context[symbol] = {
                "cross_sectional_momentum_percentile": round(percentile, 3),
                "btc_relative_return_pct": round(change - btc_change, 3),
                "market_breadth_score": round(breadth, 3),
            }
        return context

    @staticmethod
    def _ticker_for_symbol(tickers: Iterable[dict], symbol: str) -> dict | None:
        for ticker in tickers:
            if str(ticker.get("symbol", "")).upper() == symbol:
                return ticker
        return None

    async def _build_snapshot(
        self,
        ticker: dict,
        btc_trend: str,
        market_context: dict[str, float] | None = None,
        client=None,
    ) -> MarketSnapshot:
        symbol = ticker["symbol"]
        cross_sectional = market_context or {}
        if client is None:
            oi_task = self.client.get_open_interest(symbol)
            premium_task = self.client.get_premium_index(symbol)
            ratio_task = self.client.get_long_short_ratio(symbol, limit=1)
            taker_task = self.client.get_taker_buy_sell_ratio(symbol, limit=1)
            klines_5m_task = self._maybe_get_klines(symbol, interval="5m", limit=30)
            klines_1h_task = self._maybe_get_klines(symbol, interval="1h", limit=60)
            klines_4h_task = self._maybe_get_klines(symbol, interval="4h", limit=60)
        else:
            oi_task = self.client.get_open_interest(symbol, client=client)
            premium_task = self.client.get_premium_index(symbol, client=client)
            ratio_task = self.client.get_long_short_ratio(symbol, limit=1, client=client)
            taker_task = self.client.get_taker_buy_sell_ratio(symbol, limit=1, client=client)
            klines_5m_task = self._maybe_get_klines(symbol, interval="5m", limit=30, client=client)
            klines_1h_task = self._maybe_get_klines(symbol, interval="1h", limit=60, client=client)
            klines_4h_task = self._maybe_get_klines(symbol, interval="4h", limit=60, client=client)
        oi, premium, ratios, taker_ratios, klines_5m, klines_1h, klines_4h = await asyncio.gather(
            oi_task,
            premium_task,
            ratio_task,
            taker_task,
            klines_5m_task,
            klines_1h_task,
            klines_4h_task,
            return_exceptions=True,
        )
        latest_ratio = ratios[-1] if isinstance(ratios, list) and ratios and isinstance(ratios[-1], dict) else {}
        latest_taker = taker_ratios[-1] if isinstance(taker_ratios, list) and taker_ratios and isinstance(taker_ratios[-1], dict) else {}
        price_change_pct = float(ticker.get("priceChangePercent", 0) or 0)
        quote_volume_24h = float(ticker.get("quoteVolume", 0) or 0)
        oi_value = float(oi.get("openInterest", 0) or 0) if isinstance(oi, dict) else None
        funding_rate = float(premium.get("lastFundingRate", 0) or 0) if isinstance(premium, dict) else None
        long_short_ratio = float(latest_ratio.get("longShortRatio", 0) or 0)
        taker_buy_sell_ratio = float(latest_taker.get("buySellRatio", 0) or 0)
        context = self._derive_execution_context(
            price=float(ticker.get("lastPrice", 0) or 0),
            price_change_pct=price_change_pct,
            klines_5m=self._safe_klines(klines_5m),
            klines_1h=self._safe_klines(klines_1h),
            klines_4h=self._safe_klines(klines_4h),
        )
        relative_strength_score = self._relative_strength_score(
            price_change_pct=price_change_pct,
            quote_volume_24h=quote_volume_24h,
            taker_buy_sell_ratio=taker_buy_sell_ratio,
            btc_trend=btc_trend,
            funding_rate=funding_rate,
        )
        relative_weakness_score = self._relative_weakness_score(
            price_change_pct=price_change_pct,
            quote_volume_24h=quote_volume_24h,
            taker_buy_sell_ratio=taker_buy_sell_ratio,
            btc_trend=btc_trend,
            funding_rate=funding_rate,
        )
        retest_quality_score = self._retest_quality_score(
            price_change_pct=price_change_pct,
            btc_trend=btc_trend,
            funding_rate=funding_rate,
            taker_buy_sell_ratio=taker_buy_sell_ratio,
        )
        if context["breakout_acceptance_score"] > 0 and context["distance_from_breakout_level_atr"] <= 0.35:
            retest_quality_score = min(1.0, round(retest_quality_score + 0.08, 3))
        follow_through_score = self._follow_through_score(
            price_change_pct=price_change_pct,
            quote_volume_24h=quote_volume_24h,
            oi=oi_value,
            taker_buy_sell_ratio=taker_buy_sell_ratio,
        )
        if context["breakout_acceptance_score"] >= 0.65:
            follow_through_score = min(1.0, round(follow_through_score + 0.06, 3))
        market_regime = self._market_regime(
            price_change_pct=price_change_pct,
            btc_trend=btc_trend,
            taker_buy_sell_ratio=taker_buy_sell_ratio,
            quote_volume_24h=quote_volume_24h,
        )
        reversal_stage = self._reversal_stage(
            price_change_pct=price_change_pct,
            btc_trend=btc_trend,
            market_regime=market_regime,
            taker_buy_sell_ratio=taker_buy_sell_ratio,
        )
        return MarketSnapshot(
            symbol=symbol,
            price=float(ticker.get("lastPrice", 0) or 0),
            volume_24h=float(ticker.get("volume", 0) or 0),
            quote_volume_24h=quote_volume_24h,
            price_change_pct_24h=price_change_pct,
            oi=oi_value,
            funding_rate=funding_rate,
            long_short_ratio=long_short_ratio,
            taker_buy_sell_ratio=taker_buy_sell_ratio,
            btc_trend=btc_trend,
            market_regime=market_regime,
            reversal_stage=reversal_stage,
            relative_strength_score=relative_strength_score,
            relative_weakness_score=relative_weakness_score,
            cross_sectional_momentum_percentile=float(cross_sectional.get("cross_sectional_momentum_percentile", 0.5)),
            btc_relative_return_pct=float(cross_sectional.get("btc_relative_return_pct", 0.0)),
            market_breadth_score=float(cross_sectional.get("market_breadth_score", 0.5)),
            risk_adjusted_trend_score=context["risk_adjusted_trend_score"],
            sector_strength_score=relative_strength_score,
            retest_quality_score=retest_quality_score,
            follow_through_score=follow_through_score,
            htf_trend_bias=context["htf_trend_bias"],
            breakout_acceptance_score=context["breakout_acceptance_score"],
            breakout_volume_ratio=context["breakout_volume_ratio"],
            relative_volume_ratio=context["relative_volume_ratio"],
            atr=context["atr"],
            atr_pct=context["atr_pct"],
            wyckoff_effort_result_healthy=context["wyckoff_effort_result_healthy"],
            wyckoff_confirmation_score=context["wyckoff_confirmation_score"],
            taker_buy_volume_share=context["taker_buy_volume_share"],
            retest_volume_ratio=context["retest_volume_ratio"],
            directional_progress_atr=context["directional_progress_atr"],
            distance_from_vwap_atr=context["distance_from_vwap_atr"],
            distance_from_breakout_level_atr=context["distance_from_breakout_level_atr"],
        )

    def _score_snapshot(self, snapshot: MarketSnapshot) -> Candidate:
        reasons: list[str] = []
        tags: list[str] = []
        score = 0.0

        abs_change = abs(snapshot.price_change_pct_24h)
        if abs_change >= 4:
            score += 25
            tags.append("momentum")
            reasons.append("24h price movement is strong")
        if snapshot.quote_volume_24h >= self.settings.min_volume_usdt * 2:
            score += 25
            tags.append("high_liquidity")
            reasons.append("quote volume is above liquidity threshold")
        if snapshot.oi and snapshot.oi > 0:
            score += 15
            tags.append("oi_available")
            reasons.append("open interest is available")
        if snapshot.funding_rate is not None and abs(snapshot.funding_rate) < 0.001:
            score += 10
            tags.append("funding_not_overheated")
            reasons.append("funding rate is not overheated")
        if snapshot.long_short_ratio and 0.75 <= snapshot.long_short_ratio <= 1.8:
            score += 10
            reasons.append("long/short ratio is within tradable range")
        if snapshot.btc_trend in {"flat", "down" if snapshot.price_change_pct_24h < 0 else "up"}:
            score += 15
            reasons.append("BTC background is aligned with the active direction")
        if snapshot.market_regime in {"trend_or_acceleration", "uptrend_pullback", "downtrend_retest"}:
            score += 10
            tags.append("clean_regime")
            reasons.append("market regime is cleaner than late chop")
        if (
            snapshot.price_change_pct_24h < 0
            and snapshot.relative_weakness_score >= self.settings.min_relative_weakness_score
        ):
            score += 10
            tags.append("relative_weakness_leader")
            reasons.append("symbol is acting weaker than baseline")
        elif snapshot.relative_strength_score >= self.settings.min_relative_strength_score:
            score += 10
            tags.append("relative_strength_leader")
            reasons.append("symbol is acting stronger than baseline")
        if snapshot.cross_sectional_momentum_percentile >= self.settings.min_cross_sectional_leader_percentile:
            score += 4
            tags.append("cross_sectional_leader")
            reasons.append("symbol ranks in the liquid-universe momentum leaders")
        elif snapshot.cross_sectional_momentum_percentile <= self.settings.max_cross_sectional_laggard_percentile:
            score += 4
            tags.append("cross_sectional_laggard")
            reasons.append("symbol ranks in the liquid-universe momentum laggards")
        if abs(snapshot.risk_adjusted_trend_score) >= self.settings.min_risk_adjusted_trend_score:
            score += 3
            tags.append("risk_adjusted_trend")
            reasons.append("completed-candle trend is consistent across multiple horizons")
        if snapshot.atr_pct is not None and snapshot.atr_pct > self.settings.max_intraday_atr_pct:
            score -= 8
            tags.append("extreme_intraday_volatility")
            reasons.append("intraday volatility is above the strategy risk regime")
        if snapshot.follow_through_score >= self.settings.min_follow_through_score:
            score += 8
            tags.append("follow_through_good")
            reasons.append("post-trigger follow-through looks healthier")
        if snapshot.retest_quality_score >= self.settings.min_retest_quality_score:
            score += 7
            tags.append("good_retest")
            reasons.append("retest quality is constructive")
        if snapshot.breakout_acceptance_score and snapshot.breakout_acceptance_score >= self.settings.min_breakout_acceptance_score:
            score += 6
            tags.append("confirmed_breakout")
            reasons.append("breakout acceptance is being sustained")
        if snapshot.expansion_volume_ratio and snapshot.expansion_volume_ratio >= self.settings.min_relative_volume_ratio:
            score += 5
            tags.append("relative_volume_confirmed")
            reasons.append("relative volume confirms the active move")
        if not snapshot.wyckoff_effort_result_healthy:
            score -= 12
            tags.append("wyckoff_effort_result_failure")
            reasons.append("high volume is not producing enough directional price progress")
        elif snapshot.wyckoff_confirmation_score >= 0.66:
            score += 6
            tags.append("wyckoff_confirmed")
            reasons.append("volume expansion, retest effort, or taker flow confirms the price structure")
        elif snapshot.wyckoff_confirmation_score >= 0.33:
            score += 3
            tags.append("wyckoff_supportive")
            reasons.append("Wyckoff-style volume and price evidence is supportive")
        if snapshot.htf_trend_bias is not None and snapshot.htf_trend_bias >= self.settings.min_htf_trend_bias:
            score += 6
            tags.append("htf_bullish")
            reasons.append("higher timeframe trend is aligned")
        elif snapshot.htf_trend_bias is not None and snapshot.htf_trend_bias <= -self.settings.min_htf_trend_bias:
            score += 3
            tags.append("htf_bearish")
            reasons.append("higher timeframe trend is cleanly bearish")
        if snapshot.distance_from_vwap_atr is not None and snapshot.distance_from_vwap_atr > self.settings.max_distance_from_vwap_atr:
            score -= 8
            tags.append("overextended_from_vwap")
            reasons.append("price is already extended away from VWAP")
        if (
            snapshot.distance_from_breakout_level_atr is not None
            and snapshot.distance_from_breakout_level_atr > self.settings.max_distance_from_breakout_level_atr
        ):
            score -= 8
            tags.append("late_breakout_extension")
            reasons.append("entry is getting too far from the breakout level")
        if snapshot.reversal_stage == "first_reversal":
            score += 5
            tags.append("first_reversal")
            reasons.append("setup still looks like a first reversal instead of late chop")

        # Raw checklist points exceed 100 even before breakout evidence is added.
        return Candidate(snapshot=snapshot, hard_score=round(min(max(score / 2, 0), 100), 3), tags=tags, reasons=reasons)

    def _apply_onchain_signal(
        self,
        candidate: Candidate,
        signal_map: dict[str, dict],
    ) -> Candidate:
        snapshot = candidate.snapshot
        base_symbol = self._base_symbol(snapshot.symbol)
        signal = signal_map.get(base_symbol)
        if not signal:
            return candidate

        snapshot.onchain_signal_score = float(signal.get("signal_score", 0) or 0)
        snapshot.onchain_wallet_count = int(signal.get("wallet_count", 0) or 0)
        snapshot.onchain_buy_amount_usd = float(signal.get("buy_amount_usd", 0) or 0)
        snapshot.onchain_sold_ratio_percent = signal.get("sold_ratio_percent")
        snapshot.onchain_wallet_types = list(signal.get("wallet_types", []) or [])

        bonus = 0.0
        if snapshot.onchain_signal_score >= self.settings.min_onchain_signal_score:
            bonus += 12
            candidate.tags.append("onchain_signal")
            candidate.reasons.append("onchain smart-money or KOL flow supports the setup")
        if snapshot.onchain_wallet_count >= 3:
            bonus += 8
            candidate.tags.append("multi_wallet_confirmation")
            candidate.reasons.append("multiple tracked wallets hit the same token")
        if snapshot.onchain_buy_amount_usd >= 50_000:
            bonus += 6
            candidate.reasons.append("onchain buy amount is large enough to matter")
        if snapshot.onchain_sold_ratio_percent is not None and snapshot.onchain_sold_ratio_percent <= 35:
            bonus += 5
            candidate.reasons.append("tracked wallets are still largely holding")
        elif snapshot.onchain_sold_ratio_percent is not None and snapshot.onchain_sold_ratio_percent >= 70:
            bonus -= 8
            candidate.reasons.append("tracked wallets have already largely sold the move")
        if any(wallet_type.lower() in {"smart money", "smart_money", "1"} for wallet_type in snapshot.onchain_wallet_types):
            bonus += 4
        if any(wallet_type.lower() in {"kol", "influencer", "2"} for wallet_type in snapshot.onchain_wallet_types):
            bonus += 3
        if any(wallet_type.lower() in {"whale", "3"} for wallet_type in snapshot.onchain_wallet_types):
            bonus += 3

        candidate.hard_score = min(max(candidate.hard_score + bonus, 0), 100)
        return candidate

    def _apply_onchain_risk(
        self,
        candidate: Candidate,
        risk_map: dict[str, dict],
    ) -> Candidate:
        snapshot = candidate.snapshot
        base_symbol = self._base_symbol(snapshot.symbol)
        risk = risk_map.get(base_symbol)
        if not risk:
            return candidate

        snapshot.onchain_risk_level = str(risk.get("risk_level", "unknown"))
        snapshot.onchain_risk_tags = list(risk.get("risk_tags", []) or [])
        snapshot.onchain_honeypot = bool(risk.get("honeypot"))
        snapshot.onchain_is_safe_buy = risk.get("is_safe_buy")
        snapshot.onchain_top10_holder_percent = risk.get("top10_holder_percent")
        snapshot.onchain_dev_holding_percent = risk.get("dev_holding_percent")
        snapshot.onchain_bundle_holding_percent = risk.get("bundle_holding_percent")
        snapshot.onchain_suspicious_holding_percent = risk.get("suspicious_holding_percent")
        snapshot.onchain_liquidity_usd = risk.get("liquidity_usd")

        risk_level = snapshot.onchain_risk_level.upper()
        risk_tags = {tag.lower() for tag in snapshot.onchain_risk_tags}
        penalty = 0.0

        if snapshot.onchain_honeypot or snapshot.onchain_is_safe_buy is False:
            penalty -= 100
            candidate.tags.append("blocked:honeypot")
            candidate.reasons.append("onchain security marks this token as honeypot or unsafe to buy")
        if risk_level == "CRITICAL":
            penalty -= 100
            candidate.tags.append("blocked:critical_risk")
            candidate.reasons.append("onchain risk level is critical")
        elif risk_level == "HIGH":
            penalty -= 40
            candidate.reasons.append("onchain risk level is high")
        elif risk_level in {"3", "4", "5"}:
            penalty -= 35
            candidate.reasons.append("token risk control level is elevated")

        if "honeypot" in risk_tags:
            penalty -= 100
            candidate.reasons.append("token carries a honeypot tag")
        if "lowliquidity" in risk_tags:
            penalty -= 20
            candidate.reasons.append("token is tagged as low liquidity")
        if "devholdingstatussellall" in risk_tags:
            penalty -= 18
            candidate.reasons.append("developer has already sold all holdings")
        if "devholdingstatussell" in risk_tags:
            penalty -= 12
            candidate.reasons.append("developer is actively selling")

        if snapshot.onchain_liquidity_usd is not None and snapshot.onchain_liquidity_usd < 10_000:
            penalty -= 25
            candidate.reasons.append("onchain liquidity is too low")
        if snapshot.onchain_top10_holder_percent is not None and snapshot.onchain_top10_holder_percent >= 85:
            penalty -= 20
            candidate.reasons.append("top 10 holders are too concentrated")
        if snapshot.onchain_dev_holding_percent is not None and snapshot.onchain_dev_holding_percent >= 20:
            penalty -= 16
            candidate.reasons.append("developer holding percentage is too high")
        if snapshot.onchain_bundle_holding_percent is not None and snapshot.onchain_bundle_holding_percent >= 15:
            penalty -= 14
            candidate.reasons.append("bundle holding percentage is too high")
        if snapshot.onchain_suspicious_holding_percent is not None and snapshot.onchain_suspicious_holding_percent >= 10:
            penalty -= 18
            candidate.reasons.append("suspicious holding percentage is too high")

        if penalty:
            candidate.tags.append("onchain_risk_checked")
            candidate.hard_score = min(max(candidate.hard_score + penalty, 0), 100)
        return candidate

    @staticmethod
    def _btc_trend(tickers: Iterable[dict]) -> str:
        for ticker in tickers:
            if ticker.get("symbol") == "BTCUSDT":
                change = float(ticker.get("priceChangePercent", 0) or 0)
                if change > 1:
                    return "up"
                if change < -1:
                    return "down"
                return "flat"
        return "unknown"

    @staticmethod
    def _relative_strength_score(
        price_change_pct: float,
        quote_volume_24h: float,
        taker_buy_sell_ratio: float | None,
        btc_trend: str,
        funding_rate: float | None,
    ) -> float:
        score = 0.45
        if price_change_pct > 4:
            score += 0.18
        elif price_change_pct > 1.5:
            score += 0.10
        if quote_volume_24h > 100_000_000:
            score += 0.12
        if taker_buy_sell_ratio and taker_buy_sell_ratio > 1.05:
            score += 0.12
        if btc_trend in {"up", "flat"}:
            score += 0.06
        if funding_rate is not None and abs(funding_rate) < 0.001:
            score += 0.04
        return round(max(0.0, min(score, 1.0)), 3)

    @staticmethod
    def _relative_weakness_score(
        price_change_pct: float,
        quote_volume_24h: float,
        taker_buy_sell_ratio: float | None,
        btc_trend: str,
        funding_rate: float | None,
    ) -> float:
        score = 0.45
        if price_change_pct < -4:
            score += 0.18
        elif price_change_pct < -1.5:
            score += 0.10
        if quote_volume_24h > 100_000_000:
            score += 0.12
        if taker_buy_sell_ratio and taker_buy_sell_ratio < 0.95:
            score += 0.12
        if btc_trend in {"down", "flat"}:
            score += 0.06
        if funding_rate is not None and abs(funding_rate) < 0.001:
            score += 0.04
        return round(max(0.0, min(score, 1.0)), 3)

    @staticmethod
    def _retest_quality_score(
        price_change_pct: float,
        btc_trend: str,
        funding_rate: float | None,
        taker_buy_sell_ratio: float | None,
    ) -> float:
        score = 0.35
        if 1.5 <= abs(price_change_pct) <= 6:
            score += 0.20
        if (price_change_pct >= 0 and btc_trend in {"up", "flat"}) or (
            price_change_pct < 0 and btc_trend in {"down", "flat"}
        ):
            score += 0.12
        if price_change_pct >= 0 and taker_buy_sell_ratio and 1.0 <= taker_buy_sell_ratio <= 1.2:
            score += 0.15
        if price_change_pct < 0 and taker_buy_sell_ratio and 0.8 <= taker_buy_sell_ratio <= 1.0:
            score += 0.15
        if funding_rate is not None and abs(funding_rate) < 0.001:
            score += 0.08
        return round(max(0.0, min(score, 1.0)), 3)

    @staticmethod
    def _follow_through_score(
        price_change_pct: float,
        quote_volume_24h: float,
        oi: float | None,
        taker_buy_sell_ratio: float | None,
    ) -> float:
        score = 0.3
        if abs(price_change_pct) >= 4:
            score += 0.18
        if quote_volume_24h > 100_000_000:
            score += 0.18
        if oi and oi > 0:
            score += 0.12
        if price_change_pct >= 0 and taker_buy_sell_ratio and taker_buy_sell_ratio > 1.04:
            score += 0.16
        if price_change_pct < 0 and taker_buy_sell_ratio and taker_buy_sell_ratio < 0.96:
            score += 0.16
        return round(max(0.0, min(score, 1.0)), 3)

    @staticmethod
    def _market_regime(
        price_change_pct: float,
        btc_trend: str,
        taker_buy_sell_ratio: float | None,
        quote_volume_24h: float,
    ) -> str:
        if abs(price_change_pct) < 1.2 and (taker_buy_sell_ratio is None or 0.98 <= taker_buy_sell_ratio <= 1.02):
            return "range_or_chop"
        if abs(price_change_pct) >= 4 and quote_volume_24h > 100_000_000:
            return "trend_or_acceleration"
        if 1.5 <= abs(price_change_pct) <= 4 and btc_trend in {"up", "flat"}:
            return "uptrend_pullback" if price_change_pct > 0 else "downtrend_retest"
        if -4 <= price_change_pct <= -1.5 and btc_trend == "down":
            return "downtrend_retest"
        return "transition"

    @staticmethod
    def _reversal_stage(
        price_change_pct: float,
        btc_trend: str,
        market_regime: str,
        taker_buy_sell_ratio: float | None,
    ) -> str:
        if market_regime == "range_or_chop":
            return "late_reversal"
        if btc_trend == "down" and price_change_pct > 2 and (taker_buy_sell_ratio or 0) > 1.03:
            return "first_reversal"
        if btc_trend == "up" and price_change_pct < -2 and (taker_buy_sell_ratio or 9) < 0.97:
            return "first_reversal"
        return "trend"

    @staticmethod
    async def _empty_klines() -> list[list]:
        return []

    def _maybe_get_klines(self, symbol: str, interval: str, limit: int, client=None):
        get_klines = getattr(self.client, "get_klines", None)
        if get_klines is None:
            return self._empty_klines()
        if client is None:
            return get_klines(symbol, interval=interval, limit=limit)
        return get_klines(symbol, interval=interval, limit=limit, client=client)

    @staticmethod
    def _safe_klines(payload) -> list[list]:
        if not isinstance(payload, list) or not all(isinstance(item, list) for item in payload):
            return []
        return payload

    @staticmethod
    def _derive_execution_context(
        price: float,
        price_change_pct: float,
        klines_5m: list[list],
        klines_1h: list[list],
        klines_4h: list[list],
    ) -> dict[str, float | bool | None]:
        completed_5m = MarketCollector._completed_klines(klines_5m)
        completed_1h = MarketCollector._completed_klines(klines_1h)
        completed_4h = MarketCollector._completed_klines(klines_4h)
        relative_volume_ratio = MarketCollector._relative_volume_ratio(completed_5m)
        atr = MarketCollector._atr(completed_5m)
        vwap = MarketCollector._vwap(completed_5m)
        breakout_level = MarketCollector._breakout_level(completed_5m, price_change_pct)
        breakout_volume = MarketCollector._breakout_volume_ratio(completed_5m, price_change_pct, breakout_level)
        distance_from_vwap_atr = abs(price - vwap) / atr if atr > 0 and vwap > 0 else 0.0
        distance_from_breakout_level_atr = abs(price - breakout_level) / atr if atr > 0 and breakout_level > 0 else None
        breakout_acceptance_score = MarketCollector._breakout_acceptance_score(
            price=price,
            price_change_pct=price_change_pct,
            breakout_level=breakout_level,
            atr=atr,
            relative_volume_ratio=breakout_volume,
            klines_5m=completed_5m,
        )
        wyckoff = MarketCollector._wyckoff_context(
            klines_5m=completed_5m,
            price_change_pct=price_change_pct,
            atr=atr,
            breakout_level=breakout_level,
        )
        return {
            "htf_trend_bias": MarketCollector._htf_trend_bias(completed_1h, completed_4h),
            "breakout_acceptance_score": breakout_acceptance_score,
            "breakout_volume_ratio": round(breakout_volume, 4),
            "relative_volume_ratio": round(relative_volume_ratio, 3),
            "atr": round(atr, 8),
            "atr_pct": round(atr / price, 6) if atr > 0 and price > 0 else None,
            "risk_adjusted_trend_score": MarketCollector._risk_adjusted_trend_score(completed_1h, completed_4h),
            **wyckoff,
            "distance_from_vwap_atr": round(distance_from_vwap_atr, 3),
            "distance_from_breakout_level_atr": (
                round(distance_from_breakout_level_atr, 3) if distance_from_breakout_level_atr is not None else None
            ),
        }

    @staticmethod
    def _risk_adjusted_trend_score(klines_1h: list[list], klines_4h: list[list]) -> float:
        components: list[tuple[float, float]] = []
        horizons = (
            (klines_1h, 6, 0.35),
            (klines_1h, 24, 0.35),
            (klines_4h, 18, 0.30),
        )
        for klines, lookback, weight in horizons:
            closes = [float(item[4]) for item in klines if len(item) > 4 and float(item[4]) > 0]
            if len(closes) <= lookback:
                continue
            returns = [closes[index] / closes[index - 1] - 1 for index in range(1, len(closes))]
            volatility_window = returns[-min(len(returns), max(lookback, 12)) :]
            realized_volatility = max(
                pstdev(volatility_window) if len(volatility_window) > 1 else 0.0,
                sum(abs(value) for value in volatility_window) / len(volatility_window),
                1e-6,
            )
            horizon_return = closes[-1] / closes[-1 - lookback] - 1
            normalized = horizon_return / (realized_volatility * sqrt(lookback))
            components.append((max(-3.0, min(normalized, 3.0)) / 3.0, weight))

        if not components:
            return 0.0
        total_weight = sum(weight for _, weight in components)
        return round(sum(value * weight for value, weight in components) / total_weight, 3)

    @staticmethod
    def _completed_klines(klines: list[list]) -> list[list]:
        """Return only candles whose Binance close timestamp has passed."""
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        completed: list[list] = []
        for candle in klines:
            try:
                if len(candle) > 6 and int(candle[6]) > now_ms:
                    continue
                high, low, close, volume = map(float, candle[2:6])
            except (TypeError, ValueError, OverflowError):
                return []
            # Never splice a broken bar out of the confirmation window.
            if not all(isfinite(x) for x in (high, low, close, volume)):
                return []
            if not (0 < low <= close <= high) or volume < 0:
                return []
            completed.append(candle)
        return completed

    @staticmethod
    def _relative_volume_ratio(klines: list[list]) -> float:
        if len(klines) < 6:
            return 1.0
        volumes = [float(item[5]) for item in klines if len(item) > 5]
        if len(volumes) < 6:
            return 1.0
        baseline = sum(volumes[:-1]) / max(len(volumes[:-1]), 1)
        if baseline <= 0:
            return 1.0
        return max(volumes[-1] / baseline, 0.0)

    @staticmethod
    def _atr(klines: list[list], period: int = 14) -> float:
        if len(klines) < 2:
            return 0.0
        true_ranges: list[float] = []
        prev_close = float(klines[0][4])
        for candle in klines[1:]:
            high = float(candle[2])
            low = float(candle[3])
            close = float(candle[4])
            true_ranges.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
            prev_close = close
        window = true_ranges[-period:] if len(true_ranges) >= period else true_ranges
        if not window:
            return 0.0
        return sum(window) / len(window)

    @staticmethod
    def _vwap(klines: list[list]) -> float:
        if not klines:
            return 0.0
        pv = 0.0
        volume = 0.0
        for candle in klines:
            typical = (float(candle[2]) + float(candle[3]) + float(candle[4])) / 3
            candle_volume = float(candle[5])
            pv += typical * candle_volume
            volume += candle_volume
        if volume <= 0:
            return 0.0
        return pv / volume

    @staticmethod
    def _breakout_level(klines: list[list], price_change_pct: float) -> float:
        # Freeze the channel before the three confirmation bars.
        if len(klines) < 23:
            return 0.0
        lookback = klines[-23:-3]
        if price_change_pct >= 0:
            return max(float(candle[2]) for candle in lookback)
        return min(float(candle[3]) for candle in lookback)

    @staticmethod
    def _breakout_volume_ratio(klines: list[list], price_change_pct: float, level: float) -> float:
        if level <= 0 or len(klines) < 23:
            return 0.0
        baseline = sum(float(bar[5]) for bar in klines[-23:-3]) / 20
        if not isfinite(baseline) or baseline <= 0:
            return 0.0
        side = 1 if price_change_pct >= 0 else -1
        # Only an outside close can supply volume for a subsequent quiet retest.
        volumes = [float(bar[5]) for bar in klines[-3:] if side * (float(bar[4]) - level) > 0]
        return max(volumes, default=0.0) / baseline

    @staticmethod
    def _breakout_acceptance_score(
        price: float,
        price_change_pct: float,
        breakout_level: float,
        atr: float,
        relative_volume_ratio: float,
        klines_5m: list[list],
    ) -> float:
        if len(klines_5m) < 23 or not all(
            isfinite(value) and value > 0 for value in (price, breakout_level, atr, relative_volume_ratio)
        ):
            return 0.0
        if relative_volume_ratio < 1:
            return 0.0
        side = 1 if price_change_pct >= 0 else -1
        recent_closes = [float(candle[4]) for candle in klines_5m[-3:]]
        accepted = 0
        for close in recent_closes:
            if not isfinite(close) or close <= 0:
                return 0.0
            distance = side * (close - breakout_level) / atr
            if distance > 0:
                accepted += 1
            elif accepted and distance < -0.1:
                return 0.0
        distance = side * (price - breakout_level) / atr
        if not accepted or distance < -0.1:
            return 0.0
        proximity = max(0.0, 1 - abs(distance) / 1.5)
        score = 0.22 + accepted * 0.12 + min(relative_volume_ratio, 2.0) * 0.12 + proximity * 0.18
        return round(max(0.0, min(score, 1.0)), 3)

    @staticmethod
    def _wyckoff_context(
        *,
        klines_5m: list[list],
        price_change_pct: float,
        atr: float,
        breakout_level: float,
    ) -> dict[str, float | bool | None]:
        default: dict[str, float | bool | None] = {
            "wyckoff_effort_result_healthy": True,
            "wyckoff_confirmation_score": 0.0,
            "taker_buy_volume_share": None,
            "retest_volume_ratio": None,
            "directional_progress_atr": None,
        }
        if atr <= 0 or len(klines_5m) < 6:
            return default

        recent = klines_5m[-6:]
        try:
            volumes = [max(float(candle[5]), 0.0) for candle in recent]
            spreads = [max(float(candle[2]) - float(candle[3]), 0.0) for candle in recent]
            latest = recent[-1]
            latest_high = float(latest[2])
            latest_low = float(latest[3])
            latest_close = float(latest[4])
            comparison_close = float(recent[-3][4])
        except (IndexError, TypeError, ValueError):
            return default

        baseline_volume = sum(volumes[:-1]) / max(len(volumes[:-1]), 1)
        relative_volume = volumes[-1] / baseline_volume if baseline_volume > 0 else 1.0
        baseline_spread = median(spreads[:-1]) if any(spreads[:-1]) else atr
        spread_ratio = spreads[-1] / baseline_spread if baseline_spread > 0 else 1.0
        candle_range = max(latest_high - latest_low, 1e-12)
        close_location = (latest_close - latest_low) / candle_range
        direction = 1.0 if price_change_pct >= 0 else -1.0
        directional_progress_atr = direction * (latest_close - comparison_close) / atr

        taker_buy_volume_share: float | None = None
        if len(latest) > 9 and volumes[-1] > 0:
            try:
                taker_buy_volume_share = max(0.0, min(float(latest[9]) / volumes[-1], 1.0))
            except (TypeError, ValueError):
                taker_buy_volume_share = None

        effort_result_failure = relative_volume >= 1.5 and directional_progress_atr < 0.2
        accepted_breakout = (
            breakout_level > 0
            and (
                (direction > 0 and latest_close >= breakout_level)
                or (direction < 0 and latest_close <= breakout_level)
            )
        )
        closes_near_directional_edge = close_location >= 0.75 if direction > 0 else close_location <= 0.25
        strong_breakout_effort = (
            accepted_breakout
            and relative_volume >= 1.5
            and spread_ratio >= 1.2
            and closes_near_directional_edge
        )

        prior_peak_volume = max(volumes[-4:-1]) if any(volumes[-4:-1]) else baseline_volume
        retest_volume_ratio = volumes[-1] / prior_peak_volume if prior_peak_volume > 0 else None
        retest_holds = (
            breakout_level > 0
            and (
                (direction > 0 and latest_close >= breakout_level - atr * 0.1)
                or (direction < 0 and latest_close <= breakout_level + atr * 0.1)
            )
        )
        low_effort_retest = bool(
            retest_volume_ratio is not None
            and retest_volume_ratio <= 0.8
            and spreads[-1] <= atr * 0.8
            and retest_holds
        )
        taker_flow_aligned = (
            taker_buy_volume_share is not None
            and (
                (direction > 0 and taker_buy_volume_share >= 0.55)
                or (direction < 0 and taker_buy_volume_share <= 0.45)
            )
        )
        confirmation_score = sum(
            (strong_breakout_effort, low_effort_retest, taker_flow_aligned)
        ) / 3
        return {
            "wyckoff_effort_result_healthy": not effort_result_failure,
            "wyckoff_confirmation_score": round(confirmation_score, 3),
            "taker_buy_volume_share": (
                round(taker_buy_volume_share, 3)
                if taker_buy_volume_share is not None
                else None
            ),
            "retest_volume_ratio": (
                round(retest_volume_ratio, 3)
                if retest_volume_ratio is not None
                else None
            ),
            "directional_progress_atr": round(directional_progress_atr, 3),
        }

    @staticmethod
    def _ema(values: list[float], period: int) -> float:
        if not values:
            return 0.0
        alpha = 2 / (period + 1)
        ema = values[0]
        for value in values[1:]:
            ema = value * alpha + ema * (1 - alpha)
        return ema

    @staticmethod
    def _htf_trend_bias(klines_1h: list[list], klines_4h: list[list]) -> float:
        bias = 0.0
        for klines, weight in ((klines_1h, 0.45), (klines_4h, 0.45)):
            closes = [float(item[4]) for item in klines if len(item) > 4]
            if len(closes) < 20:
                continue
            ema20 = MarketCollector._ema(closes[-20:], min(20, len(closes[-20:])))
            ema50 = MarketCollector._ema(closes[-50:], min(50, len(closes[-50:])))
            last_close = closes[-1]
            if last_close >= ema20 >= ema50:
                bias += weight
            elif last_close <= ema20 <= ema50:
                bias -= weight
        if len(klines_1h) >= 6:
            closes_1h = [float(item[4]) for item in klines_1h if len(item) > 4]
            if closes_1h[-1] > closes_1h[-6]:
                bias += 0.1
            elif closes_1h[-1] < closes_1h[-6]:
                bias -= 0.1
        return round(max(-1.0, min(bias, 1.0)), 3)

    @staticmethod
    def _base_symbol(symbol: str) -> str:
        cleaned = symbol.upper()
        for quote in ("USDT", "USDC", "USD", "PERP"):
            if cleaned.endswith(quote) and len(cleaned) > len(quote):
                return cleaned[: -len(quote)]
        return cleaned

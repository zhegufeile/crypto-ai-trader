from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    env: str = "dev"
    use_simulation: bool = True
    live_trading_enabled: bool = False
    admin_api_token: str | None = None
    scheduler_enabled: bool = True
    database_url: str = "sqlite:///./crypto_ai_trader.db"

    scan_interval_seconds: int = 300
    max_candidates: int = 10
    candidate_buffer_multiplier: int = 2
    snapshot_fetch_concurrency: int = 4
    confidence_threshold: float = 0.70
    min_rr: float = 2.0
    min_volume_usdt: float = 50_000_000
    min_relative_strength_score: float = 0.58
    min_relative_weakness_score: float = 0.58
    min_cross_sectional_leader_percentile: float = 0.80
    max_cross_sectional_laggard_percentile: float = 0.20
    min_btc_relative_momentum_pct: float = 1.0
    min_long_market_breadth: float = 0.55
    max_short_market_breadth: float = 0.45
    min_risk_adjusted_trend_score: float = 0.25
    max_intraday_atr_pct: float = 0.025
    target_intraday_atr_pct: float = 0.01
    min_volatility_position_scale: float = 0.25
    min_follow_through_score: float = 0.45
    min_retest_quality_score: float = 0.52
    min_breakout_acceptance_score: float = 0.55
    min_relative_volume_ratio: float = 1.2
    min_htf_trend_bias: float = 0.15
    max_distance_from_vwap_atr: float = 1.1
    max_distance_from_breakout_level_atr: float = 0.8
    target_trailing_atr_multiplier: float = 1.5
    block_momentum_signals: bool = True
    require_strategy_card_match: bool = True
    min_unattributed_signal_score: float = 92.0
    aggressive_breakout_min_score: float = 96.0
    aggressive_breakout_min_relative_strength_score: float = 0.78
    aggressive_breakout_min_follow_through_score: float = 0.75
    aggressive_breakout_min_acceptance_score: float = 0.75
    aggressive_breakout_min_relative_volume_ratio: float = 1.8
    live_force_immediate_entry_for_testing: bool = False
    signal_strategy_tier_mode: str = "core+candidate"
    signal_strategy_card_allowlist: list[str] = Field(default_factory=list)
    strategy_trial_target_win_rate: float = 0.70
    strategy_trial_preferred_win_rate: float = 0.75
    strategy_trial_exceptional_win_rate: float = 0.84
    strategy_trial_min_confidence_bound: float = 0.60
    strategy_trial_min_closed_trades: int = 100
    strategy_trial_confidence_z: float = 1.96
    strategy_trial_require_confidence_bound: bool = True
    core_strategy_bonus_multiplier: float = 1.4
    candidate_strategy_bonus_multiplier: float = 1.0
    watchlist_strategy_bonus_multiplier: float = 0.45
    tier_score_bonus_scale: float = 0.06

    simulation_starting_balance_usdt: float = 5000
    simulation_fee_rate: float = 0.0004
    max_position_notional_usdt: float = 800
    max_open_positions: int = 5
    max_same_direction_positions: int = 4
    max_same_structure_positions: int = 5
    daily_max_loss_usdt: float = 50
    max_consecutive_losses: int = 2
    simulation_loss_cooldown_minutes: int = Field(default=0, ge=0)
    symbol_cooldown_minutes: int = 90
    pending_entry_timeout_minutes: int = 30
    trade_action_circuit_window_minutes: int = 15
    max_trade_actions_in_window: int = 6
    max_trade_state_changes_per_scan: int = 4
    blacklisted_symbols: list[str] = Field(default_factory=list)

    market_data_source: str = "binance"
    binance_base_url: str = "https://fapi.binance.com"
    binance_spot_base_url: str = "https://api.binance.com"
    binance_proxy_url: str | None = None
    binance_proxy_fallback_enabled: bool = True
    binance_api_key: str | None = None
    binance_api_secret: str | None = None
    binance_testnet: bool = False
    binance_futures_leverage: int = 5
    binance_margin_type: str = "ISOLATED"
    live_whitelisted_symbols: list[str] = Field(default_factory=list)
    live_max_total_notional_usdt: float = 600
    live_min_free_balance_usdt: float = 25
    live_order_check_seconds: int = 3
    live_protection_retry_attempts: int = 2
    live_protection_retry_delay_seconds: int = 2
    coinglass_api_key: str | None = None
    enable_onchain_signal_boost: bool = True
    onchain_signal_snapshot_file: str | None = None
    min_onchain_signal_score: float = 0.55
    onchain_risk_snapshot_file: str | None = None

    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    frontend_origins: list[str] = Field(default_factory=list)

    def model_post_init(self, __context) -> None:
        self.database_url = self._resolve_database_url(self.database_url)

    @staticmethod
    def _resolve_database_url(database_url: str) -> str:
        sqlite_prefix = "sqlite:///"
        if not database_url.startswith(sqlite_prefix):
            return database_url
        raw_path = database_url[len(sqlite_prefix) :]
        path = Path(raw_path)
        if path.is_absolute():
            return database_url
        project_root = Path(__file__).resolve().parents[1]
        return f"{sqlite_prefix}{(project_root / path).resolve()}"


@lru_cache
def get_settings() -> Settings:
    return Settings()

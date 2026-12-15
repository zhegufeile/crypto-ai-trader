from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from sqlmodel import Session

from app.config import Settings, get_settings
from app.core.signal_engine import SignalEngine
from app.data.market_collector import MarketCollector
from app.data.schema import CandidateDiagnostic
from app.storage.db import get_session
from app.storage.repositories import TradeRepository

router = APIRouter(prefix="/diagnostics", tags=["diagnostics"])


@router.get("/scans")
async def scheduled_scans(request: Request, details: bool = False) -> dict:
    monitor = request.app.state.scan_monitor
    summary = monitor.summary()
    summary["running"] = bool(request.app.state.scheduler.running)
    if details:
        summary["diagnostics"] = monitor.diagnostics
    return summary


@router.get("/candidates")
async def list_candidate_diagnostics(
    limit: int = 10,
    tier_mode: str | None = None,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> list[CandidateDiagnostic]:
    collector = MarketCollector(settings=settings)
    engine = SignalEngine(settings=settings)
    repo = TradeRepository(session)
    try:
        candidates = await collector.collect_candidates()
    except Exception:
        return []
    effective_tier_mode = tier_mode or settings.signal_strategy_tier_mode
    active = repo.list_open_trades()
    diagnostics = engine.diagnose_candidates(
        candidates,
        open_positions=len(active),
        active_trades=active,
        recent_closed_trades=repo.list_recent_closed_trades(),
        realized_pnl_today=repo.realized_pnl_since(datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)),
        strategy_tier_mode=effective_tier_mode,
    )
    return diagnostics[:limit]

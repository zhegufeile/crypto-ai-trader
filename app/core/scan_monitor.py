from collections import Counter, deque
from datetime import UTC, datetime, timedelta

from app.data.schema import CandidateDiagnostic


class ScanMonitor:
    """Process-local scheduled scans. Keep full diagnostics for only the last round."""

    def __init__(self, interval_seconds: int):
        self.started_at = datetime.now(UTC)
        self.interval_seconds = interval_seconds
        self.history: deque[tuple[datetime, str, int, int]] = deque()
        self.latest: dict | None = None
        self.diagnostics: list[CandidateDiagnostic] = []

    def _expire(self, now: datetime) -> None:
        cutoff = now - timedelta(hours=24)
        while self.history and self.history[0][0] < cutoff:
            self.history.popleft()

    def record(self, result: dict, diagnostics: list[CandidateDiagnostic]) -> None:
        now = datetime.now(UTC)
        status = result.get("status", "ok")
        if status == "busy":
            return
        if result.get("circuit_breaker"):
            status = "circuit_breaker"
        if status == "ok" and not result.get("candidates"):
            status = "empty"
        self.diagnostics = diagnostics if status == "ok" else []
        reasons = Counter(
            item.rejection_reason or "No eligible signal" for item in self.diagnostics if not item.tradeable
        )
        candidates, signals = result.get("candidates", 0), result.get("signals", 0)
        self.latest = {
            "completed_at": now,
            "status": status,
            "tier_mode": result.get("strategy_tier_mode"),
            "candidates": candidates,
            "signals": signals,
            "orders": result.get("simulated_trades", 0),
            "card_matches": sum(bool(item.strategy_matches) for item in self.diagnostics),
            "rejections": dict(reasons.most_common()),
        }
        self.history.append((now, status, candidates, signals))
        self._expire(now)

    def summary(self) -> dict:
        now = datetime.now(UTC)
        self._expire(now)
        return {
            "since": max(self.started_at, now - timedelta(hours=24)),
            "interval_seconds": self.interval_seconds,
            "rounds": len(self.history),
            "failed": sum(status == "error" for _, status, _, _ in self.history),
            "candidates": sum(count for _, _, count, _ in self.history),
            "signals": sum(count for _, _, _, count in self.history),
            "latest": self.latest,
            "stale": now - (self.latest or {}).get("completed_at", self.started_at)
            > timedelta(seconds=2 * self.interval_seconds + 30),
        }

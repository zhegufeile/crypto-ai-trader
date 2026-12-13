from app.data.schema import Candidate
from app.strategy.base import Strategy


class BreakoutStrategy(Strategy):
    name = "breakout"

    def score(self, candidate: Candidate) -> tuple[float, list[str]]:
        snapshot = candidate.snapshot
        score = 0.0
        reasons: list[str] = []
        if abs(snapshot.price_change_pct_24h) > 4:
            score += 20
            reasons.append("directional 24h breakout pressure")
        if snapshot.quote_volume_24h > 100_000_000:
            score += 15
            reasons.append("volume supports breakout")
        return score, reasons

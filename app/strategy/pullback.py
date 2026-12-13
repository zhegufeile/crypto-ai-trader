from app.data.schema import Candidate
from app.strategy.base import Strategy


class PullbackStrategy(Strategy):
    name = "pullback"

    def score(self, candidate: Candidate) -> tuple[float, list[str]]:
        snapshot = candidate.snapshot
        supportive_btc = snapshot.btc_trend in (
            {"up", "flat"} if snapshot.price_change_pct_24h >= 0 else {"down", "flat"}
        )
        if 1.5 <= abs(snapshot.price_change_pct_24h) <= 4 and supportive_btc:
            return 15, ["controlled move may suit pullback confirmation"]
        return 0, []

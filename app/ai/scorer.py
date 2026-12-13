from app.data.schema import AnalysisResult, Candidate, Direction, MarketSnapshot


def setup_quality(snapshot: MarketSnapshot, direction: Direction) -> float:
    """Continuous ranking evidence, not an estimated probability of winning."""
    short = direction == Direction.SHORT
    leadership = snapshot.relative_weakness_score if short else snapshot.relative_strength_score
    trend = snapshot.risk_adjusted_trend_score * (-1 if short else 1)
    return (
        0.25 * (snapshot.breakout_acceptance_score or 0.0)
        + 0.20 * snapshot.follow_through_score
        + 0.15 * snapshot.retest_quality_score
        + 0.15 * leadership
        + 0.10 * max(0.0, min(1.0, trend))
        + 0.15 * snapshot.wyckoff_confirmation_score
    )


class SignalScorer:
    def score(self, candidate: Candidate, analysis: AnalysisResult) -> float:
        quality = setup_quality(candidate.snapshot, analysis.direction)
        score = (
            40 * quality
            + 20 * min(analysis.rr / 3, 1)
            + 20 * analysis.confidence
            + 0.20 * candidate.hard_score
        )
        return round(max(0.0, min(score, 100)), 2)

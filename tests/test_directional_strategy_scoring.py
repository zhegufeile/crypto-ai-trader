from app.data.schema import Candidate, MarketSnapshot
from app.strategy.breakout import BreakoutStrategy
from app.strategy.momentum import MomentumStrategy
from app.strategy.pullback import PullbackStrategy


def candidate(change, ratio=1.2, btc="up", oi=1000):
    return Candidate(snapshot=MarketSnapshot(
        symbol="TESTUSDT", price=100, price_change_pct_24h=change,
        quote_volume_24h=200_000_000, taker_buy_sell_ratio=ratio,
        btc_trend=btc, oi=oi,
    ), hard_score=0)


def test_existing_open_interest_does_not_imply_rising_participation():
    strategy = BreakoutStrategy()
    assert strategy.score(candidate(5, oi=1000))[0] == strategy.score(candidate(5, oi=0))[0]


def test_breakout_and_momentum_scores_are_directionally_symmetric():
    long = candidate(7, ratio=1.2)
    short = candidate(-7, ratio=1 / 1.2, btc="down")
    for strategy in (BreakoutStrategy(), MomentumStrategy()):
        assert strategy.score(long)[0] == strategy.score(short)[0]
    assert MomentumStrategy().score(candidate(-7, ratio=1.2))[0] < MomentumStrategy().score(short)[0]


def test_bearish_pullback_requires_supportive_btc_backdrop():
    assert PullbackStrategy().score(candidate(-2, btc="down"))[0] == 15
    assert PullbackStrategy().score(candidate(-2, btc="up"))[0] == 0

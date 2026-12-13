from app.knowledge.kol_import import RawKOLPost
from app.knowledge.kol_pipeline import KOLPipeline


def test_kol_pipeline_deduplicates_and_filters():
    posts = [
        RawKOLPost(author="a", text="BTCUSDT breakout on volume and OI rising", symbols=["BTCUSDT"]),
        RawKOLPost(author="a", text="BTCUSDT breakout on volume and OI rising", symbols=["BTCUSDT"]),
        RawKOLPost(author="b", text="gm frens", symbols=[]),
    ]

    pipeline = KOLPipeline()
    result = pipeline.run(posts)

    assert result.unique_post_count == 2
    assert len(result.kept_posts) == 1
    assert len(result.rejected_posts) == 1
    assert len(result.cards) == 1
    assert result.cards[0].source_posts == 1


def test_persist_posts_keeps_author_and_manual_strategy_separate(monkeypatch, tmp_path):
    from sqlmodel import Session, create_engine

    from app.knowledge import kol_persistence
    from app.knowledge.strategy_store import StrategyStore
    from app.storage import db
    from app.storage.repositories import KOLPostRepository

    engine = create_engine("sqlite://")
    monkeypatch.setattr(db, "engine", engine)
    store = StrategyStore(tmp_path)
    monkeypatch.setattr(kol_persistence, "StrategyStore", lambda: store)
    post = RawKOLPost(
        author="a", text="BTCUSDT breakout on volume and OI rising",
        created_at="2026-04-17T13:00:00Z", tags=["test"], likes=5,
    )
    result = KOLPipeline().run([post])
    kol_persistence.persist_posts([post], strategy_name="manual")
    assert not store.list_cards()
    kol_persistence.persist_posts(result.kept_posts, cards=result.cards)

    with Session(engine) as session:
        repo = KOLPostRepository(session)
        for strategy in ("a", "manual"):
            (row,) = repo.list_posts(strategy)
            assert row.author == "a"
            assert row.raw_payload == post.model_dump_json()
            assert (row.symbols, row.tags, row.likes) == ("BTCUSDT", "test", 5)
    assert (tmp_path / f"{result.cards[0].name}.json").is_file()
    assert (tmp_path / f"{result.cards[0].name}.md").is_file()

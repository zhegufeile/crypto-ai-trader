from collections.abc import Iterable, Sequence

from sqlmodel import Session

from app.knowledge.distiller import StrategyCard
from app.knowledge.kol_import import RawKOLPost
from app.knowledge.strategy_store import StrategyStore
from app.storage import db
from app.storage.repositories import KOLPostRepository


def persist_posts(
    posts: Iterable[RawKOLPost],
    *,
    strategy_name: str | None = None,
    cards: Sequence[StrategyCard] = (),
) -> None:
    db.init_db()
    with Session(db.engine) as session:
        repo = KOLPostRepository(session)
        for post in posts:
            repo.save_post(
                strategy_name=post.author if strategy_name is None else strategy_name,
                raw_payload=post.model_dump_json(),
                **post.model_dump(),
            )
    if cards:
        store = StrategyStore()
        for card in cards:
            store.save(card)
            store.save_markdown(card)

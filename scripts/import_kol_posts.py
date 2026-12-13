import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.knowledge.distiller import KolStrategyDistiller
from app.knowledge.kol_import import load_posts
from app.knowledge.kol_persistence import persist_posts
from app.knowledge.strategy_store import StrategyStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Import KOL raw posts and create strategy card.")
    parser.add_argument("name")
    parser.add_argument("input_file", type=Path)
    parser.add_argument("--creator", default="manual_import")
    parser.add_argument("--format", choices=["json", "md"], default="json")
    parser.add_argument(
        "--input-format",
        choices=["auto", "json", "md", "txt"],
        default="auto",
        help="Override input parsing when the file extension is ambiguous.",
    )
    args = parser.parse_args()

    raw_posts = load_posts(args.input_file, args.input_format)
    card = KolStrategyDistiller().distill(
        args.name,
        [post.text for post in raw_posts],
        creator=args.creator,
    )
    store = StrategyStore()
    path = store.save(card) if args.format == "json" else store.save_markdown(card)
    persist_posts(raw_posts, strategy_name=args.name)
    print(f"saved {path}")
    print(f"imported {len(raw_posts)} posts")


if __name__ == "__main__":
    main()

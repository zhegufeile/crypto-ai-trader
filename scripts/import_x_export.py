import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.data.x_client import XExportAdapter
from app.knowledge.kol_pipeline import KOLPipeline
from app.knowledge.kol_persistence import persist_posts


def main() -> None:
    parser = argparse.ArgumentParser(description="Import X/Twitter export files into the KOL pipeline.")
    parser.add_argument("input_file", type=Path)
    parser.add_argument("--input-format", choices=["auto", "json", "csv", "txt", "md"], default="auto")
    parser.add_argument("--persist", action="store_true", help="Persist normalized posts and cards.")
    args = parser.parse_args()

    adapter = XExportAdapter()
    raw_posts = adapter.load_raw_posts(args.input_file, args.input_format)
    pipeline = KOLPipeline()
    result = pipeline.run(raw_posts)

    if args.persist:
        persist_posts(result.kept_posts, cards=result.cards)

    print(
        {
            "input_posts": len(raw_posts),
            "unique_posts": result.unique_post_count,
            "kept_posts": len(result.kept_posts),
            "rejected_posts": len(result.rejected_posts),
            "clusters": len(result.clusters),
            "cards": len(result.cards),
            "card_names": [card.name for card in result.cards],
        }
    )


if __name__ == "__main__":
    main()

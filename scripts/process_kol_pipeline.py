import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.knowledge.kol_import import load_posts
from app.knowledge.kol_pipeline import KOLPipeline
from app.knowledge.kol_persistence import persist_posts


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the KOL pipeline: dedupe, filter, cluster, distill.")
    parser.add_argument("input_file", type=Path)
    parser.add_argument("--input-format", choices=["auto", "json", "md", "txt"], default="auto")
    parser.add_argument("--persist", action="store_true", help="Persist raw posts and strategy cards.")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON output summary.")
    args = parser.parse_args()

    raw_posts = load_posts(args.input_file, args.input_format)
    pipeline = KOLPipeline()
    result = pipeline.run(raw_posts)

    if args.persist:
        persist_posts(result.kept_posts, cards=result.cards)

    summary = {
        "input_posts": len(raw_posts),
        "unique_posts": result.unique_post_count,
        "kept_posts": len(result.kept_posts),
        "rejected_posts": len(result.rejected_posts),
        "clusters": len(result.clusters),
        "cards": len(result.cards),
        "card_names": [card.name for card in result.cards],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.output:
        args.output.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()

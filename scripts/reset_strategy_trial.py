import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlmodel import Session

from app.storage.db import engine, init_db
from app.storage.repositories import (
    SignalRepository,
    StrategyMetricRepository,
    TradeFeeRepository,
    TradeJournalRepository,
    TradeRepository,
)


CONFIRMATION = "RESET_NEW_STRATEGY_TRIAL"


def reset_strategy_trial(session: Session) -> dict[str, int | str]:
    return {
        "status": "ok",
        "signals_deleted": SignalRepository(session).delete_all(),
        "positions_deleted": TradeRepository(session).delete_all(),
        "journal_deleted": TradeJournalRepository(session).delete_all(),
        "fees_deleted": TradeFeeRepository(session).delete_all(),
        "strategy_metrics_deleted": StrategyMetricRepository(session).delete_all(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Reset simulation performance data after an external database backup."
    )
    parser.add_argument(
        "--confirm",
        required=True,
        help=f"Required safety token: {CONFIRMATION}",
    )
    args = parser.parse_args()
    if args.confirm != CONFIRMATION:
        parser.error(f"--confirm must equal {CONFIRMATION}")

    init_db()
    with Session(engine) as session:
        result = reset_strategy_trial(session)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()

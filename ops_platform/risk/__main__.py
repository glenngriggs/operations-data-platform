"""Staffing risk model commands.

python -m ops_platform.risk train    # train, calibrate and save a new model version
python -m ops_platform.risk score    # score upcoming slots and locations, refresh serving
python -m ops_platform.risk drift    # exit 99 when no retrain is needed
python -m ops_platform.risk report   # write an HTML report
"""

import argparse
import logging
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ops_platform.loader.warehouse import open_warehouse
from ops_platform.risk import drift, report, score, train
from ops_platform.risk.bundle import load_latest
from ops_platform.risk.config import RiskSettings
from ops_platform.risk.dataset import prepare
from ops_platform.settings import configure_logging

log = logging.getLogger("ops_platform.risk")

# Airflow's BashOperator marks a task skipped on this exit code, so the retrain DAG
# stops cleanly when the model is fine.
NO_RETRAIN = 99
# A season long: a shorter window of rolling-rate features holds too few independent
# values, and PSI swings with noise. Measured in docs/model-card.md.
DRIFT_WINDOW = timedelta(days=91)


def main() -> int:
    parser = argparse.ArgumentParser(description="Staffing risk model")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("train", help="train and save a new model version")
    commands.add_parser("score", help="score upcoming slots and locations")
    commands.add_parser("drift", help=f"check drift; exit {NO_RETRAIN} if no retrain is needed")
    report_args = commands.add_parser("report", help="write the HTML report")
    report_args.add_argument("--out", type=Path, default=Path("data/reports/staffing-risk.html"))
    args = parser.parse_args()

    configure_logging()
    settings = RiskSettings.from_env()
    now = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
    warehouse = open_warehouse("transformer")
    try:
        if args.command == "train":
            train.train(warehouse, settings)
        elif args.command == "score":
            bundle = load_latest(settings.model_dir)
            if bundle is None:
                log.info("No model saved yet; training one first")
                bundle = train.train(warehouse, settings)
            score.score_shifts(warehouse, bundle, now)
            score.score_locations(warehouse, now)
            score.export_serving(warehouse, settings.serving_path)
        elif args.command == "drift":
            if not score.table_exists(warehouse, "features", "feat_shift_risk"):
                log.info("No features built yet; nothing to check")
                return NO_RETRAIN
            recent = warehouse.read_frame(
                "select * from features.feat_shift_risk"
                f" where prediction_time >= '{now - DRIFT_WINDOW:%Y-%m-%d %H:%M:%S}'"
            )
            decision = drift.check(
                load_latest(settings.model_dir),
                prepare(recent),
                now,
                settings.retrain_psi,
                settings.retrain_max_age_days,
            )
            log.info("Retrain: %s (%s)", "yes" if decision.retrain else "no", decision.reason)
            if not decision.retrain:
                return NO_RETRAIN
        elif args.command == "report":
            bundle = load_latest(settings.model_dir)
            if bundle is None:
                raise SystemExit("No model saved yet: run `python -m ops_platform.risk train`")
            report.write(warehouse, bundle, args.out, now)
    finally:
        warehouse.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

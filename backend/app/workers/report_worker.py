"""Run the local report queue worker against the configured database."""

import argparse
import logging
import math
import sys
import time

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.db.session import create_db_engine, create_session_factory
from app.services.report_jobs import process_next_report_job


def main() -> int:
    parser = argparse.ArgumentParser(description="Process local report jobs.")
    parser.add_argument("--once", action="store_true", help="Process at most one queued job.")
    parser.add_argument("--poll-interval", type=float, default=2.0)
    args = parser.parse_args()
    if not math.isfinite(args.poll_interval) or args.poll_interval <= 0:
        parser.error("--poll-interval must be positive")
    settings = get_settings()
    if settings.database_url is None:
        print("DATABASE_URL is required.", file=sys.stderr)
        return 1
    engine = create_db_engine(settings.database_url.get_secret_value())
    factory = create_session_factory(engine)
    try:
        while True:
            try:
                with factory.begin() as db:
                    processed = process_next_report_job(db)
            except SQLAlchemyError:
                logging.getLogger(__name__).exception("Report queue database operation failed")
                if args.once:
                    return 1
                time.sleep(args.poll_interval)
                continue
            if args.once:
                return 0
            if not processed:
                time.sleep(args.poll_interval)
    except KeyboardInterrupt:
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())

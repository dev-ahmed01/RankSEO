"""Worker entry point: ``python -m rankseo.worker``."""

from __future__ import annotations

import argparse
import logging

from . import tasks  # noqa: F401  - registers the job handlers
from .config import get_settings
from .jobs import Worker, registered_kinds


def main() -> None:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="RankSEO background worker")
    parser.add_argument("--concurrency", type=int, default=settings.worker_concurrency)
    parser.add_argument(
        "--kinds", default="", help=f"comma-separated subset of: {', '.join(registered_kinds())}"
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    kinds = [k.strip() for k in args.kinds.split(",") if k.strip()] or None
    Worker(concurrency=args.concurrency, kinds=kinds).run()


if __name__ == "__main__":  # pragma: no cover
    main()

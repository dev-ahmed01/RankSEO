"""Cadence defaults for Phase 6.

Every value here is a configurable engineering default this codebase
chose, never a requirement Google imposes. Consistent with Batch 1's
documented architecture decision (a DB-polled job queue, no Celery/Redis
beat scheduler — see docs/architecture.md), the actual wall-clock trigger
for these cadences is a host-level cron invoking the CLI commands this
phase adds (``python -m rankseo.cli sweep-experiments``), not an in-process
timer. See docs/EXPERIMENTATION_ENGINE.md for the exact recommended
crontab lines.
"""

from __future__ import annotations

from datetime import date

#: How often search-performance data is expected to be re-synced — already
#: the Phase 2 daily-sync cadence; restated here only for documentation.
DAILY_SYNC_INTERVAL_DAYS = 1

#: How often new metadata candidates are (re)generated for a site, when
#: driven by the scheduled sweep rather than a manual "Generate" click.
WEEKLY_GENERATION_INTERVAL_DAYS = 7

#: The default length of both the baseline and the observation window.
DEFAULT_OBSERVATION_DAYS = 28

#: Mirrors PublishingPolicy.min_interval_days_between_changes' own default
#: (Phase 5) — restated here because an experiment's observation window and
#: the publishing policy's change-interval floor should normally agree,
#: even though they are enforced independently by their own modules.
MIN_CHANGE_INTERVAL_DAYS = 28

#: After this many consecutive non-improved terminal outcomes for the same
#: page, the adaptive engine forces "pause" instead of "regenerate" — see
#: actions.py. Prevents an endless regenerate/measure/fail loop ("churn").
CHURN_LIMIT = 3


def is_window_complete(window_end: date, *, today: date | None = None) -> bool:
    return (today or date.today()) > window_end

"""Phase 6 — SEO experimentation and continuous learning.

Pipeline: an experiment (``experiments.py``) observes a page (optionally
alongside a matched control group) across a baseline and an observation
window; ``metrics.py`` aggregates real Search Console data for each window
from the exact same ``search_page_daily`` grain Phase 2/3/4 already use;
``statistics.py`` and ``contamination.py`` turn those aggregates into one of
six explicit decisions (``engine.py``); ``actions.py`` proposes — and, only
when explicitly authorised, applies — a next action; ``learning.py`` folds
a sufficiently-supported outcome into this site's own, never
cross-tenant, knowledge base.

No decision in this package is ever presented as proof of a real-world
search ranking outcome from a synthetic or simulated dataset — see
docs/EXPERIMENTATION_ENGINE.md.
"""

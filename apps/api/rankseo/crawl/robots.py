"""robots.txt parsing with Google-style longest-match semantics."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

MAX_ROBOTS_BYTES = 500_000


@dataclass(slots=True)
class Rule:
    pattern: str
    allow: bool
    regex: re.Pattern[str]
    specificity: int


@dataclass(slots=True)
class RobotsGroup:
    agents: list[str] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    crawl_delay: float | None = None


@dataclass(slots=True)
class RobotsFile:
    exists: bool = False
    fetch_status: int | None = None
    sitemaps: list[str] = field(default_factory=list)
    groups: list[RobotsGroup] = field(default_factory=list)
    raw_bytes: int = 0
    parse_error: str | None = None
    # No robots.txt (404) means crawling is allowed; a 5xx means it is not.
    fail_closed: bool = False

    def _group_for(self, user_agent: str) -> RobotsGroup | None:
        agent = user_agent.lower()
        best: tuple[int, RobotsGroup] | None = None
        wildcard: RobotsGroup | None = None
        for group in self.groups:
            for raw in group.agents:
                token = raw.lower()
                if token == "*":
                    wildcard = group if wildcard is None else wildcard
                    continue
                if agent.startswith(token) or token in agent:
                    if best is None or len(token) > best[0]:
                        best = (len(token), group)
        if best:
            return best[1]
        return wildcard

    def can_fetch(self, user_agent: str, url: str) -> bool:
        if self.fail_closed:
            return False
        if not self.exists:
            return True
        group = self._group_for(user_agent)
        if group is None or not group.rules:
            return True
        path = _request_path(url)
        best: Rule | None = None
        for rule in group.rules:
            if rule.regex.match(path):
                if best is None or rule.specificity > best.specificity or (
                    rule.specificity == best.specificity and rule.allow and not best.allow
                ):
                    best = rule
        if best is None:
            return True
        return best.allow

    def crawl_delay(self, user_agent: str) -> float | None:
        group = self._group_for(user_agent)
        return group.crawl_delay if group else None


def _request_path(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    return path


def _compile(pattern: str) -> re.Pattern[str]:
    """Translate a robots path pattern (``*`` wildcard, ``$`` anchor) to a regex."""
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    out: list[str] = []
    for char in body:
        if char == "*":
            out.append(".*")
        else:
            out.append(re.escape(char))
    expr = "".join(out)
    return re.compile("^" + expr + ("$" if anchored else ""))


def parse_robots(text: str, *, status_code: int | None = None, raw_bytes: int = 0) -> RobotsFile:
    robots = RobotsFile(exists=True, fetch_status=status_code, raw_bytes=raw_bytes)
    current: RobotsGroup | None = None
    starting_group = True
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field_name, _, value = line.partition(":")
        key = field_name.strip().lower()
        value = value.strip()
        if key == "user-agent":
            if not value:
                continue
            if not starting_group or current is None:
                current = RobotsGroup()
                robots.groups.append(current)
                starting_group = True
            current.agents.append(value)
            continue
        if key == "sitemap":
            if value:
                robots.sitemaps.append(value)
            continue
        if current is None:
            continue
        starting_group = False
        if key in ("allow", "disallow"):
            allow = key == "allow"
            if not value:
                # "Disallow:" with empty value allows everything; "Allow:" empty is ignored.
                if not allow:
                    current.rules.append(Rule("", True, _compile("/"), 0))
                continue
            pattern = unquote(value) if "%" in value else value
            if not pattern.startswith("/") and not pattern.startswith("*"):
                pattern = "/" + pattern
            current.rules.append(Rule(pattern, allow, _compile(pattern), len(pattern.rstrip("$"))))
        elif key == "crawl-delay":
            try:
                current.crawl_delay = max(0.0, float(value))
            except ValueError:
                continue
    return robots


def robots_url_for(origin: str) -> str:
    return origin.rstrip("/") + "/robots.txt"

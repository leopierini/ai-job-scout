"""Pipeline helpers for LinkedIn hiring posts: the post-only dedup key and the run log's funnel and yield lines.

Private to jobscout.pipeline and the command line.
"""

import re

from jobscout._text import plural
from jobscout.db import Database
from jobscout.models import JobState
from jobscout.normalize import fold
from jobscout.sources import SearchYield
from jobscout.sources.linkedin_posts import LANGUAGES

NOT_FROM_TEAM = "Not from the hiring team"  # the reason stored when the AI gave none
EXCLUDED_PLACE = "Excluded place"

# Free-filter reasons in the order the funnel names them, each as (one, many).
_SET_ASIDE_WORDS: dict[str, tuple[str, str]] = {
    "company pages": ("company page", "company pages"),
    "recruiters": ("recruiter", "recruiters"),
    "not about hiring": ("not about hiring", "not about hiring"),
    "job lists": ("job list", "job lists"),
}
_PROFILE = re.compile(r"/in/([^/?#]+)", re.IGNORECASE)


def profile_slug(url: str) -> str:
    """The `/in/<slug>` part of a LinkedIn profile link, lower-cased ("" when the link has none)."""
    match = _PROFILE.search(url)
    return match.group(1).strip().lower() if match else ""


def post_dedup_key(author_url: str, title: str) -> str:
    """`post|<profile slug>|<folded title>`: two posts by one author for the same roles share it, and it can never
    equal a job's key. "" (nothing to compare) without a profile link: two unknown authors are never merged."""
    slug = profile_slug(author_url)
    return f"post|{slug}|{fold(title)}" if slug else ""


def search_yield(db: Database, searches: list[SearchYield], min_score: int) -> list[dict]:
    """What each search gave, read from each passed post's current row: a post found by two searches counts for
    each, and a post bought again counts with the state it already has."""
    out = []
    for s in searches:
        states = [row.state for pk in s.passed if (row := db.get(pk)) is not None]
        out.append(
            {
                "phrase": s.phrase,
                "language": s.language,
                "found": s.found,
                "passed": len(s.passed),
                "from_team": sum(st in (JobState.KEPT, JobState.BELOW_THRESHOLD) for st in states),
                "at_or_above": sum(st == JobState.KEPT for st in states),
                "waiting": sum(st == JobState.SCRAPED for st in states),
                "min_score": min_score,
            }
        )
    return out


def funnel_line(data: dict) -> str:
    """"LinkedIn posts: 25 found, 6 company pages, 8 recruiters, 7 not from the hiring team, 4 scored": what
    the run's searches found and where it went, zero parts left out (but "scored" always said)."""
    parts = [f"{data.get('found', 0)} found"]
    set_aside: dict[str, int] = data.get("set_aside", {})
    reasons = [*_SET_ASIDE_WORDS, *(r for r in set_aside if r not in _SET_ASIDE_WORDS)]
    for reason in reasons:
        n = set_aside.get(reason, 0)
        if n:
            one, many = _SET_ASIDE_WORDS.get(reason, (reason, reason))
            parts.append(plural(n, one, many))
    if seen := data.get("seen_before", 0):
        parts.append(f"{seen} seen before")
    if not_own := sum(data.get("not_own_team", {}).values()):
        parts.append(f"{not_own} not from the hiring team")
    parts.append(f"{data.get('scored', 0)} scored")
    return "LinkedIn posts: " + ", ".join(parts)


def yield_line(entry: dict) -> str:
    """"founder's associate, English: 12 found, 9 after free filters, 5 from the hiring team, 1 at or above 70",
    plus ", N waiting" for posts not read yet; a search that found nothing says only "0 found"."""
    language = LANGUAGES.get(entry["language"], (entry["language"],))[0]
    head = f"{entry['phrase']}, {language}: {entry['found']} found"
    if not entry["found"]:
        return head
    line = (
        f"{head}, {entry['passed']} after free filters, {entry['from_team']} from the hiring team,"
        f" {entry['at_or_above']} at or above {entry['min_score']}"
    )
    if entry.get("waiting"):
        line += f", {entry['waiting']} waiting"
    return line

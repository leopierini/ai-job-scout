"""LinkedIn posts by people hiring for their own team, searched through an Apify actor.

Each role phrase becomes one first-person query per language and one actor run. A post has no title, company or
location until the AI reads it, so `parse_item` leaves them empty. Free filters drop what is surely not a hiring
manager's post (company pages, recruiters, own news, job lists) before anything is stored or scored.
"""

import re
import threading
from collections.abc import Callable

from jobscout.errors import ApifyError
from jobscout.models import POST_SOURCE, Job
from jobscout.settings import LinkedInPostsSettings
from jobscout.sources import (
    DESCRIPTION_LIMIT,
    AreaResult,
    SearchArea,
    SearchYield,
    as_str,
    posted_date,
    web_url,
)
from jobscout.sources.apify import ApifyClient

# language code -> (name used as the Job's area, query template); each template uses 3 of LinkedIn's 5 operators
LANGUAGES: dict[str, tuple[str, str]] = {
    "en": ("English", '("I\'m hiring" OR "my team" OR "join my team") AND "{phrase}"'),
    "it": ("Italian", '("stiamo assumendo" OR "nel mio team" OR "cerchiamo") AND "{phrase}"'),
}
_DAILY_LIMIT_SECONDS = 30 * 3600  # a daily run is 24 hours plus overlap; the slack covers one that starts late
_ACTIVITY_ID = re.compile(r"(?<!\d)\d{19}(?!\d)")
_RECRUITER_HEADLINE = re.compile(
    r"recruit|talent acquisition|headhunt|staffing|\bsourcer|hotlist|job alert|career coach|executive search"
    r"|people\s*(?:&|and)\s*culture|human resources|selezione del personale",
    re.IGNORECASE,
)
_OWN_NEWS = re.compile(
    r"\bmy role\b(?:\s+(?:at|with)\s+[^.,\n]{1,60}?)?\s+(?:has\s+|was\s+|just\s+)?ended\b(?!\s+up)"
    r"|looking for my next opportunity|completed my internship"
    r"|(?:\bi['\u2019]?m|\bi am)\s+open to work\b(?!\s+(?:from|with|on|across)\b)",
    re.IGNORECASE,
)
# A first-person hiring phrase: a post that has one is never dropped as own news, whatever else it says.
_HIRING_PHRASE = re.compile(
    r"\b(?:i['\u2019]m|i am|we['\u2019]re|we are|my team is)\s+hiring\b|\bhiring for\b|\bjoin my team\b"
    r"|\bstiamo assumendo\b|\bnel mio team\b",
    re.IGNORECASE,
)
_SHORT_LINK = re.compile(r"lnkd\.in\b", re.IGNORECASE)
_MIN_TEXT = 40
_MAX_SHORT_LINKS = 4


def _clean(phrase: str) -> str:
    """The phrase without double quotes and with its spaces collapsed."""
    return " ".join(re.sub(r'["“”]', " ", phrase).split())


def query(phrase: str, language: str) -> str:
    """The LinkedIn search for one role phrase: the phrase without double quotes, as the one quoted term."""
    return LANGUAGES[language][1].format(phrase=_clean(phrase))


def phrases(queries: list[str]) -> list[str]:
    """The role phrases to search, each once: repeats that differ only in case, quotes or spaces are dropped
    (the first spelling is kept), so the same search is never paid for twice."""
    seen: set[str] = set()
    out: list[str] = []
    for phrase in queries:
        key = _clean(phrase).casefold()
        if key not in seen:
            seen.add(key)
            out.append(phrase)
    return out


def languages_for(kept: list[str]) -> list[str]:
    """The languages to search for the posting languages the user keeps: English alone when none are chosen."""
    if not kept:
        return ["en"]
    return [code for code in LANGUAGES if code in kept]


def period(window_seconds: int) -> str:
    """The actor's `datePosted` for a window. Never longer than a week: older posts mean leads who may have hired."""
    return "PAST_24_HOURS" if window_seconds <= _DAILY_LIMIT_SECONDS else "PAST_WEEK"


def _is_person(item: dict) -> bool:
    author_type = as_str(item.get("authorType")).strip().lower()
    if author_type:
        return author_type == "person"
    return "/in/" in as_str(item.get("authorLinkedinUrl"))


def set_aside_reason(item: dict) -> str | None:
    """Why a post is dropped for free, or None to keep it. Only signals that were right every time in the spike."""
    if not _is_person(item):
        return "company pages"
    if _RECRUITER_HEADLINE.search(as_str(item.get("authorHeadline"))):
        return "recruiters"
    text = as_str(item.get("text")).strip()
    if len(text) < _MIN_TEXT or (not _HIRING_PHRASE.search(text) and _OWN_NEWS.search(text)):
        return "not about hiring"
    if len(_SHORT_LINK.findall(text)) >= _MAX_SHORT_LINKS:
        return "job lists"
    return None


def _job_id(item: dict) -> str:
    for key in ("postUrn", "postUrl"):
        if match := _ACTIVITY_ID.search(as_str(item.get(key))):
            return match.group()
    return ""


def parse_item(item: dict, phrase: str, language: str) -> Job | None:
    """One actor item as a Job with the post's text and author; None without an activity id."""
    job_id = _job_id(item)
    if not job_id:
        return None
    return Job(
        source=POST_SOURCE,
        job_id=job_id,
        title="",
        company="",
        location="",
        url=web_url(item.get("postUrl")),
        description=as_str(item.get("text")).strip()[:DESCRIPTION_LIMIT],
        posted=posted_date(item.get("postedAt")),
        keyword=phrase,
        area=LANGUAGES[language][0],
        recruiter=as_str(item.get("authorName")).strip(),
        recruiter_title=as_str(item.get("authorHeadline")).strip(),
        recruiter_url=web_url(item.get("authorLinkedinUrl")),
    )


class LinkedInPostsSource:
    """Hiring posts: one search area per language, one actor run per role phrase."""

    name = POST_SOURCE

    def __init__(
        self,
        settings: LinkedInPostsSettings,
        languages: list[str],
        apify: ApifyClient,
        cancel: threading.Event,
    ) -> None:
        self._settings = settings
        self._languages = languages
        self._apify = apify
        self._cancel = cancel

    def areas(self) -> list[SearchArea]:
        searches = len(phrases(self._settings.queries))
        return [
            SearchArea(
                f"{self.name}:{lang}",
                f"LinkedIn posts, {LANGUAGES[lang][0]}",
                self.name,
                searches,
                {"language": lang},
            )
            for lang in self._languages
        ]

    def search_area(
        self,
        area: SearchArea,
        window_seconds: int,
        progress: Callable[[int, int, int], None],
    ) -> AreaResult:
        """Run every role phrase in this language. Stops at the first Apify error or when cancelled."""
        s = self._settings
        language = area.params["language"]
        queries = phrases(s.queries)
        total = len(queries)
        jobs: dict[str, Job] = {}
        set_aside: dict[str, int] = {}
        searches: list[SearchYield] = []
        billed = 0
        error: ApifyError | None = None
        complete = True
        progress(0, total, 0)
        for done, phrase in enumerate(queries):
            if self._cancel.is_set():
                complete = False
                break
            payload = {
                "keywords": [query(phrase, language)],
                "datePosted": period(window_seconds),
                "sort": "RELEVANCE",
                "maxPosts": s.max_posts_per_search,
            }
            try:
                items = self._apify.run_actor(s.actor, payload)
            except ApifyError as exc:
                error, complete = exc, False
                break
            billed += len(items)  # Apify bills every returned item, the ones dropped below included
            passed: list[str] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                try:
                    if reason := set_aside_reason(item):
                        set_aside[reason] = set_aside.get(reason, 0) + 1
                        continue
                    job = parse_item(item, phrase, language)
                except Exception:  # noqa: BLE001 - one malformed item must not lose the area's paid results
                    continue
                if job is None:
                    continue
                if job.pk not in passed:
                    passed.append(job.pk)
                jobs.setdefault(job.job_id, job)
            searches.append(SearchYield(phrase, language, len(items), passed))
            progress(done + 1, total, len(jobs))
        return AreaResult(
            jobs=list(jobs.values()),
            billed=billed,
            complete=complete,
            error=error,
            set_aside=set_aside,
            searches=searches,
        )

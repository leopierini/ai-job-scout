"""Pipeline helpers that drop excluded places and duplicates. Private to jobscout.pipeline."""

from dataclasses import dataclass

from jobscout.db import Database
from jobscout.language import other_language
from jobscout.models import JobState
from jobscout.normalize import PlaceMatcher, TermMatcher


@dataclass
class FilterCounts:
    checked: int
    new: int  # found by this run and passed the filter
    waiting: int  # passed the filter but found by an earlier run (cancelled, or over the scoring limit)
    duplicates: int
    excluded: int  # every job dropped before scoring: the three counts below added up
    places: int = 0
    titles: int = 0
    languages: int = 0


def filter_scraped(
    db: Database,
    places: PlaceMatcher,
    found_now: set[str],
    titles: TermMatcher | None = None,
    languages: frozenset[str] = frozenset(),
) -> FilterCounts:
    """Mark scraped jobs in excluded places, with an excluded title word or clearly written in a language not in
    `languages` EXCLUDED, and repeats DUPLICATE; the first seen stays.

    `found_now`: the pks this run inserted, to tell new jobs from ones waiting since an earlier run.
    """
    rows = db.jobs_in_state(JobState.SCRAPED)  # oldest first, in insertion order
    seen = db.scored_matches() if rows else set()
    changes: list[tuple[JobState, str]] = []
    survivors: set[str] = set()
    dups = by_place = by_title = by_language = 0
    for row in rows:
        if places.match(row.location):
            changes.append((JobState.EXCLUDED, row.pk))
            by_place += 1
        elif titles is not None and titles.match(row.title):
            changes.append((JobState.EXCLUDED, row.pk))
            by_title += 1
        elif other_language(f"{row.title}\n{row.description}", languages):
            changes.append((JobState.EXCLUDED, row.pk))
            by_language += 1
        elif row.dedup_key.strip("|") and row.dedup_key in seen:
            changes.append((JobState.DUPLICATE, row.pk))
            dups += 1
        else:
            survivors.add(row.pk)
            seen.add(row.dedup_key)
    db.mark_filtered(changes)
    new = len(survivors & found_now)
    excluded = by_place + by_title + by_language
    return FilterCounts(len(rows), new, len(survivors) - new, dups, excluded, by_place, by_title, by_language)

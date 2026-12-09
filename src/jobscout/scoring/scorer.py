"""Score jobs in batches with one retry for jobs the model skipped."""

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from jobscout._text import plural
from jobscout.errors import ProviderError
from jobscout.models import Job, PostReading, ScoreResult
from jobscout.scoring.parse import parse_post_readings, parse_scores
from jobscout.scoring.prompt import build_post_prompt, build_prompt
from jobscout.scoring.providers import Provider
from jobscout.settings import ScoringSettings

UNEXPECTED = "The AI request failed unexpectedly."


@dataclass
class ScoreOutcome:
    results: list[ScoreResult] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class PostOutcome:
    results: list[PostReading] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


OnResults = Callable[[list[ScoreResult]], None]
OnReadings = Callable[[list[PostReading]], None]
Prompter = Callable[[list[Job]], str]
Parser = Callable[[str, set[str]], tuple[list, set[str]]]
Outcome = ScoreOutcome | PostOutcome


def _ask(
    batch: list[Job], provider: Provider, prompt: Prompter, parse: Parser
) -> tuple[list, list[Job], str | None]:
    """Send one batch. Returns the results, the items left without one, and an error message."""
    try:
        text = provider.complete(prompt(batch))
    except ProviderError as exc:
        return [], batch, str(exc)
    except Exception:  # noqa: BLE001 - one broken batch must not lose the others; the text may hold secrets
        return [], batch, UNEXPECTED
    results, missing = parse(text, {j.pk for j in batch})
    return results, [j for j in batch if j.pk in missing], None


def _hand_over(results: list, out: Outcome, on_results: Callable[[list], None]) -> None:
    """Give paid-for results to the caller at once, so nothing is lost if a later batch crashes."""
    out.results += results
    if results:
        on_results(results)


def _ignore(_results: list) -> None:
    pass


def _run_batch(
    batch: list[Job], provider: Provider, prompt: Prompter, parse: Parser, missing_message: Callable[[int], str],
    cancel: threading.Event, out: Outcome, on_results: Callable[[list], None],
) -> None:
    results, missing, error = _ask(batch, provider, prompt, parse)
    _hand_over(results, out, on_results)
    if missing and error is None and not cancel.is_set():
        retried, missing, error = _ask(missing, provider, prompt, parse)
        _hand_over(retried, out, on_results)
    out.failed += [j.pk for j in missing]
    if error:
        out.errors.append(error)
    elif missing:
        out.errors.append(missing_message(len(missing)))


def _run_batches(
    items: list[Job], provider: Provider, prompt: Prompter, parse: Parser, missing_message: Callable[[int], str],
    batch_size: int, on_progress: Callable[[int, int], None], cancel: threading.Event, out: Outcome,
    on_results: Callable[[list], None],
) -> None:
    """Work through `items` batch by batch, with one retry for what the model skipped, filling `out`."""
    total = len(items)
    on_progress(0, total)
    for start in range(0, total, batch_size):
        if cancel.is_set():
            out.failed += [j.pk for j in items[start:]]
            break
        batch = items[start : start + batch_size]
        _run_batch(batch, provider, prompt, parse, missing_message, cancel, out, on_results)
        on_progress(start + len(batch), total)


def score_jobs(
    jobs: list[Job],
    provider: Provider,
    profile_md: str,
    cfg: ScoringSettings,
    today: date,
    on_progress: Callable[[int, int], None],
    cancel: threading.Event,
    on_results: OnResults = _ignore,
) -> ScoreOutcome:
    """Score `jobs` batch by batch. `on_results` gets each batch's scores (and the retry's) as soon as they arrive."""
    out = ScoreOutcome()
    _run_batches(
        jobs, provider, lambda batch: build_prompt(profile_md, cfg, batch, today), parse_scores,
        lambda n: f"The AI didn't return a valid score for {plural(n, 'job')}.",
        cfg.batch_size, on_progress, cancel, out, on_results,
    )
    return out


def read_posts(
    posts: list[Job],
    provider: Provider,
    profile_md: str,
    cfg: ScoringSettings,
    today: date,
    on_progress: Callable[[int, int], None],
    cancel: threading.Event,
    on_results: OnReadings = _ignore,
) -> PostOutcome:
    """Read `posts` batch by batch, as `score_jobs` does for jobs: who is hiring, the roles and the fit."""
    out = PostOutcome()
    _run_batches(
        posts, provider, lambda batch: build_post_prompt(profile_md, cfg, batch, today), parse_post_readings,
        lambda n: f"The AI didn't return a valid reading for {plural(n, 'post')}.",
        cfg.batch_size, on_progress, cancel, out, on_results,
    )
    return out

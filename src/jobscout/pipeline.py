"""One run: clean up, search, filter, score, save. Every step reports StepEvents (the run's log)."""

import threading
from collections.abc import Callable
from datetime import datetime
from typing import Self

import httpx

from jobscout import _dedup as dedup
from jobscout import _output_sync as sync
from jobscout import _posts as posts
from jobscout import _search as search
from jobscout import emails
from jobscout._steps import STEPS, UNEXPECTED, StepResult, StepRunner, ignore  # noqa: F401 - STEPS is public here
from jobscout._text import plural
from jobscout.cleanup import ClosedChecker, archive_closed, closed_candidates, run_cleanup
from jobscout.closed import ClosedCheck, Progress, check_closed
from jobscout.costs import APIFY_BOARDS, PAID_SOURCES, START_FEES_USD, billed_cost, closed_check_cost
from jobscout.db import Database
from jobscout.errors import ApifyError, ConfigError, NotionError
from jobscout.models import HIRERS, POST_SOURCE, JobRow, JobState, PostReading, RunSummary, ScoreResult, StepEvent
from jobscout.normalize import PlaceMatcher, TermMatcher, dedup_key
from jobscout.outputs.notion import NotionClient
from jobscout.outputs.webhook import WebhookOutput
from jobscout.scoring.parse import post_title
from jobscout.scoring.providers import FakeProvider, Provider, make_provider
from jobscout.scoring.scorer import read_posts, score_jobs
from jobscout.settings import OutputSettings, Secrets, Settings
from jobscout.sources import AreaResult, SearchYield, Source
from jobscout.sources import sample as sample_mode
from jobscout.sources.apify import ApifyClient
from jobscout.sources.atsindex import AtsIndexSource
from jobscout.sources.builtineurope import BuiltInEuropeSource
from jobscout.sources.careers import CareerPagesSource
from jobscout.sources.indeed import IndeedSource
from jobscout.sources.himalayas import HimalayasSource
from jobscout.sources.jobgether import JobgetherSource
from jobscout.sources.remoteok import RemoteOkSource
from jobscout.sources.remotive import RemotiveSource
from jobscout.sources.linkedin import LinkedInSource
from jobscout.sources.linkedin_posts import LinkedInPostsSource, languages_for
from jobscout.sources.sample import SamplePostsSource, SampleSource, sample_answers, sample_post_answers
from jobscout.sources.vcboards import VcBoardsSource
from jobscout.sources.wellfound import WellfoundSource
from jobscout.sources.wttj import WttjSource
from jobscout.sources.yc import YcSource
from jobscout.startup_places import apply_shared

COUNT_KEYS = (
    "archived", "closed", "searched", "billed_linkedin", "billed_indeed", *(f"billed_{name}" for name in APIFY_BOARDS),
    f"billed_{POST_SOURCE}", "new", "duplicates", "excluded", "scored", "kept", "below", "failed_scoring",
    "delivered", "delivery_failed", "posts_set_aside", "posts_not_own_team", "emails_looked_up", "emails_found",
)  # fmt: skip

_APIFY_BOARD_SOURCES = {"wttj": WttjSource, "wellfound": WellfoundSource, "yc": YcSource, "atsindex": AtsIndexSource}


_AfterSave = Callable[[list[ScoreResult], list[str]], None]  # scores still sent to outputs; posts that left them


class _PostSearches:
    """What this run's searches of LinkedIn posts found, for the Score step's funnel and yield per search."""

    def __init__(self) -> None:
        self.found = 0
        self.set_aside: dict[str, int] = {}
        self.searches: list[SearchYield] = []

    def add(self, result: AreaResult) -> None:
        self.found += sum(s.found for s in result.searches)  # every item returned, the ones set aside included
        for reason, n in result.set_aside.items():
            self.set_aside[reason] = self.set_aside.get(reason, 0) + n
        self.searches += result.searches

    def passed(self) -> set[str]:
        return {pk for s in self.searches for pk in s.passed}


class _Heartbeat:
    """Wraps the AI provider: the run shows a sign of life before every (possibly long) AI call."""

    def __init__(self, provider: Provider, beat: Callable[[], None]) -> None:
        self._provider, self._beat = provider, beat

    def complete(self, prompt: str) -> str:
        self._beat()
        return self._provider.complete(prompt)


class Pipeline(StepRunner):
    def __init__(
        self,
        settings: Settings,
        secrets: Secrets,
        db: Database,
        profile_md: str,
        sources: list[Source],
        provider: Provider | None,
        *,
        notion: NotionClient | None = None,
        webhook: WebhookOutput | None = None,
        now: Callable[[], datetime] = datetime.now,
        on_event: Callable[[StepEvent], None] = ignore,
        cancel: threading.Event | None = None,
        client: httpx.Client | None = None,
        closed_check: ClosedChecker | None = None,
        apify: ApifyClient | None = None,
    ) -> None:
        super().__init__(db, on_event, cancel)
        self._settings = settings
        self._secrets = secrets
        self._profile_md = profile_md
        self._sources = sources
        self._provider = provider
        self._notion = notion
        self._webhook = webhook
        self._now = now
        self._client = client  # owned: closed by close()
        self._closed_check = closed_check  # None: jobs that stopped taking applications are not looked for
        self._checked: set[str] | None = None  # pks checked for closing this run; None: not checked at cleanup
        self._start_fees = 0.0
        self._closed_cost = 0.0
        self._apify = apify  # None: no work email is looked up (a sample run, a re-score, or the lookup is off)
        self._email_cost = 0.0
        self._start_time = now()
        self._counts: dict[str, int] = {}
        self._billed: dict[str, int] = {}
        self._notion_blocked = False  # Notion's statuses couldn't be read: push nothing there this run
        self._found_now: set[str] = set()  # pks this run's search inserted
        self._post_searches: _PostSearches | None = None  # None: the posts source did not search this run
        self._not_own_team: dict[str, int] = {}  # posts the AI read as not from the hiring team, by hirer
        self._posts_scored = 0  # posts the AI read as from the hiring team

    def close(self) -> None:
        if self._client is not None:
            self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # --- runs -------------------------------------------------------------

    def run(self, trigger: str = "cli", override_days: int | None = None, run_id: int | None = None) -> RunSummary:
        return self._execute(
            trigger,
            {
                "cleanup": self._cleanup,
                "search": lambda: self._search(override_days),
                "filter": self._filter,
                "score": self._score,
                "save": lambda: self._save(look_up_emails=True),
            },
            run_id,
        )

    def rescore(self, trigger: str = "cli", run_id: int | None = None) -> RunSummary:
        """Score again every stored job still To review (AI tokens only, never Apify), then save."""
        return self._execute(trigger, {"score": self._rescore, "save": self._save}, run_id)

    def _execute(
        self, trigger: str, steps: dict[str, Callable[[], StepResult]], run_id: int | None = None
    ) -> RunSummary:
        """Run the steps. A `run_id` is a run the caller already started (the server answers with it first)."""
        self._start_time = self._now()
        self._run_id = run_id if run_id is not None else self._db.start_run(trigger, self._start_time)
        self._counts = dict.fromkeys(COUNT_KEYS, 0)
        self._billed = {}
        self._closed = set()
        self._checked = None
        self._start_fees = 0.0
        self._closed_cost = 0.0
        self._email_cost = 0.0
        self._notion_blocked = False
        self._found_now = set()
        self._post_searches = None
        self._not_own_team = {h: 0 for h in HIRERS if h != "own_team"}
        self._posts_scored = 0
        status, error = "error", UNEXPECTED
        try:
            status, error = self._run_steps(steps)
        except BaseException:
            self._close_open_steps()
            raise
        finally:
            summary = RunSummary(
                run_id=self._run_id,
                status=status,
                counts=dict(self._counts),
                cost_usd=billed_cost(self._billed, self._settings) + self._start_fees + self._closed_cost + self._email_cost,
                error=error,
            )
            self._db.finish_run(self._run_id, summary)
        return summary

    def _beat(self) -> None:
        self._db.heartbeat(self._run_id)

    def _apply_threshold(self) -> None:
        """A changed minimum score applies to stored scores too, without asking the AI again. It runs after
        the Notion read-back: a job marked Applied there is no longer To review, so it is never dropped."""
        self._db.apply_threshold(self._settings.scoring.min_score)

    # --- 1. cleanup -------------------------------------------------------

    def _cleanup(self) -> StepResult:
        changes = not_archived = 0
        if self._notion is not None:
            try:
                changes = sync.read_back_notion_statuses(
                    self._db, self._notion, self._settings.outputs.notion.database_id
                )
            except NotionError as exc:
                # Without Notion's statuses a job marked Applied there could be archived: archive nothing,
                # and push nothing to Notion this run.
                self._notion_blocked = True
                self._apply_threshold()
                return StepResult(f"Nothing archived: couldn't read statuses from Notion. {exc}")
        self._apply_threshold()
        archived = run_cleanup(self._db, self._settings, self._now().date())
        closed, note = self._archive_closed(closed_candidates(self._db.tracked(), self._settings.cleanup))
        archived += closed
        self._counts["archived"] = len(archived)
        if self._notion is not None:
            include_below = self._settings.scoring.send_below_threshold
            not_archived = sync.archive_orphaned_pages(self._db, self._notion, include_below, self._beat)
        message = f"{len(archived)} archived"
        if closed:
            message += f" ({len(closed)} closed)"
        if note:
            message += f" · closed-job check: {note}"
        if changes:
            message += f" · {plural(changes, 'status change')} from Notion"
        if not_archived:
            message += f" · {plural(not_archived, 'Notion page')} not archived"
        return StepResult(message, data={"archived": [{"id": pk, "reason": why} for pk, why in archived]})

    def _archive_closed(self, rows: list[JobRow]) -> tuple[list[tuple[str, str]], str]:
        """Archive the rows that no longer take applications: (pk, reason) for each, and why a part of the
        check was skipped ("" when nothing was). Each job is checked once per run."""
        if self._closed_check is None:
            return [], ""
        if self._checked is None:
            self._checked = set()
        rows = [r for r in rows if r.pk not in self._checked]
        self._checked.update(r.pk for r in rows)
        def progress(done: int, total: int) -> None:
            self._emit("running", f"Checking {done} of {total} kept jobs", done, total)

        archived, result = archive_closed(self._db, rows, self._closed_check, progress=progress)
        self._closed_cost += closed_check_cost(result.linkedin_jobs, result.actor_runs)
        self._counts["closed"] = self._counts.get("closed", 0) + len(archived)
        return archived, result.note

    # --- 2. search --------------------------------------------------------

    def _search(self, override_days: int | None) -> StepResult:
        plan = [(source, area) for source in self._sources for area in source.areas()]
        if not plan:
            return StepResult("No searches configured", status="skipped")
        total = sum(area.searches for _, area in plan)
        searches_done = postings = 0
        incomplete: list[str] = []
        areas: list[dict] = []
        stop: str | None = None  # an Apify limit or a rejected token: no further Apify search can succeed
        free_done = False  # a free source (no Apify) completed an area

        def summary() -> str:
            return f"{searches_done} of {plural(total, 'search', 'searches')} · {plural(postings, 'posting')}"

        for source, area in plan:
            self._check_cancel(summary())
            if stop is not None and source.name in PAID_SOURCES:
                continue  # the free sources still run
            area_done = 0

            def progress(done: int, area_total: int, found: int) -> None:
                nonlocal area_done
                area_done = done
                message = (
                    f"{area.label}: {done} of {plural(area_total, 'search', 'searches')}"
                    f" · {plural(postings + found, 'posting')} so far"
                )
                self._emit("running", message, searches_done + done, total)

            seconds, may_commit = search.area_window(
                self._db, area, self._start_time, self._settings.windows, override_days
            )
            result = search.search(source, area, seconds, progress)
            # Save first: these results are paid for, whatever happens next.
            self._found_now.update(
                self._db.insert_scraped(
                    result.jobs, {j.pk: dedup_key(j.title, j.company, j.location) for j in result.jobs}
                )
            )
            # Board sources report one completed search for each actor reply, including empty
            # datasets. A refused or cancelled query never reaches that progress update.
            self._start_fees += START_FEES_USD.get(source.name, 0.0) * area_done
            searches_done += area_done
            postings += len(result.jobs)
            self._counts["searched"] += len(result.jobs)
            self._billed[source.name] = self._billed.get(source.name, 0) + result.billed
            if f"billed_{source.name}" in self._counts:
                self._counts[f"billed_{source.name}"] += result.billed
            if source.name == POST_SOURCE:
                self._post_searches = self._post_searches or _PostSearches()
                self._post_searches.add(result)
                self._counts["posts_set_aside"] += sum(result.set_aside.values())
            error = result.error
            complete = result.complete and error is None
            areas.append(
                {
                    "key": area.key, "label": area.label, "postings": len(result.jobs), "billed": result.billed,
                    "complete": complete, "error": str(error) if error else None,
                }
            )  # fmt: skip
            if complete:
                free_done = free_done or source.name not in PAID_SOURCES
                if may_commit:
                    self._db.commit_window(area.key, self._start_time)
            elif error is not None and error.kind in search.STOP_ALL:
                stop = str(error)
            elif error is not None:
                incomplete.append(f"{area.label} ({error})")
            else:
                self._check_cancel(summary())  # the source stopped early because of a cancel

        data = {"areas": areas}
        if stop is not None and not free_done:
            return StepResult(stop, status="error", done=searches_done, total=total, data=data)
        message = summary()
        if stop is not None:
            message += f" · Apify searches stopped: {stop}"
        if incomplete:
            message += f" · incomplete, retried next run: {'; '.join(incomplete)}"
        if not any(a["complete"] for a in areas):
            first = next((a["error"] for a in areas if a["error"]), "")
            error_text = f"No search completed. {first}".strip()
            return StepResult(message, "error", searches_done, total, data, error_text)
        return StepResult(message, done=searches_done, total=total, data=data)

    # --- 3. filter --------------------------------------------------------

    def _filter(self) -> StepResult:
        f = self._settings.filters
        c = dedup.filter_scraped(
            self._db,
            PlaceMatcher(f.excluded_countries, f.excluded_cities),
            self._found_now,
            TermMatcher(f.excluded_title_words),
            frozenset(f.languages),
        )
        self._counts.update(new=c.new, duplicates=c.duplicates, excluded=c.excluded)
        message = f"{c.new} new · {plural(c.duplicates, 'duplicate')} · {plural(c.places, 'excluded place')}"
        if c.titles:
            message += f" · {plural(c.titles, 'excluded title')}"
        if c.languages:
            message += f" · {c.languages} in another language"
        if c.waiting:
            message += f" · {c.waiting} waiting from earlier runs"
        return StepResult(message, done=c.checked, total=c.checked)

    # --- 4. score ---------------------------------------------------------

    def _score(self) -> StepResult:
        if self._provider is None:
            return StepResult("No AI provider configured", status="skipped")
        cap = self._settings.scoring.max_jobs_per_run
        waiting = self._db.jobs_in_state(JobState.SCRAPED)
        batch = waiting if cap is None else waiting[:cap]  # the cap counts jobs and posts together
        scored, failed, errors = self._score_rows(batch, self._provider)
        self._check_cancel(f"{scored} of {len(batch)} scored")
        retry = failed + len(waiting) - len(batch)
        return self._score_result(scored, errors, len(batch), f"{retry} will be retried next run" if retry else None)

    def _rescore(self) -> StepResult:
        """Score the candidates in place: a job whose new score fails keeps its previous score and state."""
        if self._provider is None:
            return StepResult("No AI provider configured", status="skipped")
        cfg = self._settings.scoring
        notes: list[str] = []
        notion = self._notion
        if notion is not None:
            # Notion's statuses first: a job marked Applied there is no longer a candidate.
            try:
                changes = sync.read_back_notion_statuses(self._db, notion, self._settings.outputs.notion.database_id)
            except NotionError as exc:
                self._notion_blocked, notion = True, None
                notes.append(f"Notion not updated: couldn't read statuses from Notion. {exc}")
            else:
                notes += [f"{plural(changes, 'status change')} from Notion"] if changes else []
        self._apply_threshold()
        rows = self._db.rescore_rows()
        not_archived = 0

        def requeue(results: list[ScoreResult], dropped: list[str]) -> None:
            nonlocal not_archived
            not_archived += sync.mark_rescored(
                self._db, notion, results, cfg.min_score, cfg.send_below_threshold, self._beat
            )
            # A post set aside leaves every output as a job that fell below the minimum does, whatever
            # `send_below_threshold` says: a score under any minimum (0 to 100) and "below not sent".
            gone = [ScoreResult(pk, -1, "", [], "", "") for pk in dropped]
            not_archived += sync.mark_rescored(self._db, notion, gone, cfg.min_score, False, self._beat)

        scored, _failed, errors = self._score_rows(rows, self._provider, requeue)
        self._check_cancel(f"{scored} of {len(rows)} scored")
        # A late reply to a job already moved by the user was answered but deliberately ignored.
        unchanged = len(rows) - self._counts["scored"] - self._counts["posts_not_own_team"] - self._counts["excluded"]
        result = self._score_result(scored, errors, len(rows), f"{plural(unchanged, 'job')} kept {'its' if unchanged == 1 else 'their'} previous score" if unchanged else None)
        if not_archived:
            notes.append(f"{plural(not_archived, 'Notion page')} not archived")
        result.message = " · ".join([result.message, *notes])
        return result

    def _score_rows(
        self, rows: list[JobRow], provider: Provider, after_save: _AfterSave | None = None
    ) -> tuple[int, int, list[str]]:
        """Score the jobs with the job prompt, then read the posts with the post prompt, each in their own batches.
        Returns how many the AI answered, how many it did not, and the errors. `after_save` gets each batch's
        scores still meant for the outputs and the pks of the posts that left them."""
        cfg = self._settings.scoring
        jobs = [r for r in rows if r.source != POST_SOURCE]
        post_rows = {r.pk: r for r in rows if r.source == POST_SOURCE}
        total = len(rows)

        def progress(offset: int) -> Callable[[int, int], None]:
            def report(done: int, _total: int) -> None:
                self._emit("running", f"{offset + done} of {total} scored", offset + done, total)

            return report

        def save(results: list[ScoreResult]) -> None:
            # Each batch is saved as soon as it is paid for: a crash later in the step loses nothing.
            saved = [r for r in results if self._db.save_score(r, cfg.min_score)]
            for r in saved:
                self._counts["kept" if r.score >= cfg.min_score else "below"] += 1
            self._counts["scored"] += len(saved)
            if after_save is not None:
                after_save(saved, [])

        provider = _Heartbeat(provider, self._beat)
        today = self._now().date()
        outcome = score_jobs(
            jobs, provider, self._profile_md, cfg, today, progress(0), self._cancel, on_results=save
        )
        answered, failed, errors = len(outcome.results), len(outcome.failed), list(outcome.errors)
        if post_rows:
            read = read_posts(
                list(post_rows.values()), provider, self._profile_md, cfg, today, progress(len(jobs)), self._cancel,
                on_results=lambda readings: self._save_readings(readings, post_rows, after_save),
            )  # fmt: skip
            answered, failed, errors = answered + len(read.results), failed + len(read.failed), errors + read.errors
        self._counts["failed_scoring"] += failed
        return answered, failed, errors

    def _save_readings(
        self, readings: list[PostReading], rows: dict[str, JobRow], after_save: _AfterSave | None
    ) -> None:
        """Store what the AI read in one batch of posts. Only "own_team" makes a lead (kept or below, as a job), and
        not in an excluded place; any other hirer is set aside with the AI's reason, whatever its score."""
        cfg, f = self._settings.scoring, self._settings.filters
        places = PlaceMatcher(f.excluded_countries, f.excluded_cities)
        leads: list[ScoreResult] = []
        dropped: list[str] = []
        for r in readings:
            if r.hirer != "own_team":
                if not self._db.set_aside(r.pk, r.reason or posts.NOT_FROM_TEAM):
                    continue
                self._not_own_team[r.hirer] = self._not_own_team.get(r.hirer, 0) + 1
                self._counts["posts_not_own_team"] += 1
                dropped.append(r.pk)
                continue
            self._posts_scored += 1
            if places.match(r.location):
                if not self._db.set_aside(r.pk, posts.EXCLUDED_PLACE):
                    continue
                self._counts["excluded"] += 1
                dropped.append(r.pk)
                continue
            title = post_title(r.roles)
            key = posts.post_dedup_key(rows[r.pk].recruiter_url, title)
            if not self._db.save_post_reading(r, title, cfg.min_score, key):
                continue
            self._counts["kept" if r.score >= cfg.min_score else "below"] += 1
            self._counts["scored"] += 1
            leads.append(ScoreResult(r.pk, r.score, r.reason, r.flags, r.start_date, r.deadline))
        if after_save is not None:
            after_save(leads, dropped)

    def _score_result(self, scored: int, errors: list[str], total: int, note: str | None) -> StepResult:
        """Message "{done} of {total} scored"; the step fails only when every job failed with an AI error."""
        message = f"{scored} of {total} scored"
        if note:
            message += f" · {note}"
        if errors:
            message += f" · {errors[0]}"
        if not_own := sum(self._not_own_team.values()):
            message += f" · {plural(not_own, 'post')} not from the hiring team"
        data: dict = {"errors": errors}
        if self._post_searches is not None:
            data["posts"] = self._posts_data(self._post_searches)
        if total and not scored and errors:
            return StepResult(message, "error", scored, total, data, errors[0])
        return StepResult(message, done=scored, total=total, data=data)

    def _posts_data(self, found: _PostSearches) -> dict:
        """The Score step's account of this run's posts: the funnel, and what each search gave."""
        return {
            "found": found.found,
            "set_aside": dict(found.set_aside),
            "seen_before": len(found.passed() - self._found_now),
            "not_own_team": dict(self._not_own_team),
            "scored": self._posts_scored,
            "searches": posts.search_yield(self._db, found.searches, self._settings.scoring.min_score),
        }

    # --- 5. save ----------------------------------------------------------

    def _save(self, look_up_emails: bool = False) -> StepResult:
        """`look_up_emails`: a run (never a re-score) looks up the leads' work emails before anything is sent."""
        self._counts["duplicates"] += self._db.drop_kept_duplicates()
        closed: list[tuple[str, str]] = []
        note = ""
        if self._checked is not None and not self._notion_blocked:  # checked at cleanup: now the jobs kept since
            closed, note = self._archive_closed(closed_candidates(self._db.tracked(), self._settings.cleanup))
            self._counts["archived"] += len(closed)
        email_note = self._look_up_emails() if look_up_emails else ""
        csv_note = sync.auto_export_csv(self._db, self._settings.outputs.csv)
        include_below = self._settings.scoring.send_below_threshold
        sends: list[Callable[[], bool]] = []
        if self._webhook is not None:
            hook = self._webhook
            # The webhook gets each job once; only Notion follows status changes.
            for row in self._db.deliveries_needed(sync.WEBHOOK, include_below, sync_status=False):
                sends.append(lambda row=row: sync.deliver_webhook(self._db, hook, row))
        email_left_out = False
        if self._notion is not None and not self._notion_blocked:
            notion, database_id = self._notion, self._settings.outputs.notion.database_id
            notion_rows = self._db.deliveries_needed(sync.NOTION, include_below)
            if any(row.recruiter_email for row in notion_rows):
                try:  # once per run, before the first send: an older database may lack the email property
                    notion.ensure_email_property(database_id)
                except NotionError:
                    notion.include_email, email_left_out = False, True
            for row in notion_rows:
                sends.append(lambda row=row: sync.deliver_notion(self._db, notion, database_id, row))
        delivered = failed = 0

        def message() -> str:
            return f"{self._counts['kept']} kept · {delivered} sent · {failed} failed"

        for send in sends:
            self._check_cancel(message())
            if send():
                delivered += 1
            else:
                failed += 1
            self._emit("running", message(), delivered + failed, len(sends))
        self._counts.update(delivered=delivered, delivery_failed=failed)
        final = message()
        if closed:
            final += f" · {len(closed)} closed"
        if note:
            final += f" · closed-job check: {note}"
        if email_note:
            final += f" · {email_note}"
        if csv_note:
            final += f" · {csv_note}"
        if email_left_out:
            final += " · emails left out of Notion this run"
        return StepResult(final, done=delivered + failed, total=len(sends))

    def _look_up_emails(self) -> str:
        """Look up a work email for the best kept leads, before the CSV and the first send, so they carry it.
        Returns the Save message's part ("" when nothing was looked up). An Apify error fails nothing."""
        cap = self._settings.linkedin_posts.max_email_lookups_per_run
        if self._apify is None or cap <= 0:
            return ""
        rows = self._db.email_candidates(cap)  # read now: a lead marked Not interested since scoring is left out
        if not rows:
            return ""
        if self._cancel.is_set():  # nothing paid for after a cancel; the send loop below stops the step
            return ""
        # Free first: a link with no profile in it can never be matched, and a profile looked up before keeps
        # that lookup's answer. Neither is sent (or paid for) again.
        settled, rows = emails.settle(rows, emails.known_emails(self._db.checked_profiles()))
        copied = self._store_emails(settled)
        if not rows:
            return f"{plural(copied, 'email')} found" if copied else ""
        self._emit("running", f"Looking up {plural(len(rows), 'email')}")
        try:
            found = emails.look_up(rows, self._apify)
        except ApifyError as exc:
            return f"email lookup: {emails.lookup_error(exc)}"
        self._email_cost += emails.profiles_sent(rows) * emails.EMAIL_PRICE_USD  # billed, answer or not
        if not found:  # nothing usable came back: marking the leads would lose them for good
            parts = [f"{plural(copied, 'email')} found"] if copied else []
            return " · ".join([*parts, "email lookup: no usable answer from the actor; tried again next run"])
        n = self._store_emails(found)
        self._counts["emails_looked_up"] += len(found)
        return f"{plural(n + copied, 'email')} found"

    def _store_emails(self, found: dict[str, str]) -> int:
        """Mark each lead as looked up with its email ("" for none); returns how many got one."""
        for pk, email in found.items():
            self._db.set_email_checked(pk, email)
            if email:
                sync.requeue(self._db, pk)  # an output that already has the lead gets it again, with the email
        n = sum(1 for email in found.values() if email)
        self._counts["emails_found"] += n
        return n


def build_pipeline(
    settings: Settings,
    secrets: Secrets,
    db: Database,
    profile_md: str,
    *,
    sample: bool = False,
    for_rescore: bool = False,
    paced: bool = False,
    on_event: Callable[[StepEvent], None] = ignore,
    cancel: threading.Event | None = None,
) -> Pipeline:
    """Wire a pipeline from settings. Raises ConfigError before anything is spent.

    `for_rescore`: no sources (a re-score never searches), so no Apify token is needed.
    `paced`: a sample run pauses briefly between steps so its progress can be watched (the app turns this on).
    """
    cancel = cancel if cancel is not None else threading.Event()
    if sample:
        quiet = settings.model_copy(update={"outputs": OutputSettings()})
        pace = sample_mode.PACE_SECONDS if paced else 0.0  # read through the module so tests can set it to 0
        provider = FakeProvider(answers=sample_answers() | sample_post_answers(), delay=pace, cancel=cancel)
        return Pipeline(
            quiet, secrets, db, profile_md,
            [SampleSource(cancel, pace=pace), SamplePostsSource(cancel, pace=pace)], provider,
            on_event=on_event, cancel=cancel,
        )  # fmt: skip
    if settings.scoring.provider == "fake":
        raise ConfigError("Pick an AI provider first.")
    settings = apply_shared(settings)  # each startup source gets "What and where to search" in its own format

    li, ind = settings.linkedin, settings.indeed
    # An enabled source with nothing to search is skipped, not an error.
    use_linkedin = not for_rescore and li.enabled and bool(li.keywords) and bool(li.regions)
    use_indeed = not for_rescore and ind.enabled and bool(ind.queries) and bool(ind.countries) and bool(ind.job_types)
    boards = [] if for_rescore else [n for n in APIFY_BOARDS if getattr(settings, n).enabled and getattr(settings, n).queries]
    posts_cfg = settings.linkedin_posts
    post_languages = languages_for(settings.filters.languages)  # none when only other languages are kept
    use_posts = not for_rescore and posts_cfg.enabled and bool(posts_cfg.queries) and bool(post_languages)
    free = [] if for_rescore else _free_sources_in_use(settings)
    uses_apify = use_linkedin or use_indeed or bool(boards) or use_posts
    if uses_apify and not secrets.apify_token:
        raise ConfigError("Add your Apify token first.")
    provider = make_provider(settings.scoring, secrets)
    notion_cfg, hook_cfg = settings.outputs.notion, settings.outputs.webhook
    if notion_cfg.enabled and not secrets.notion_token:
        raise ConfigError("Notion is on but has no token. Add your Notion token, or turn Notion off.")
    if notion_cfg.enabled and not notion_cfg.database_id:
        raise ConfigError("Notion is on but has no database yet. Create the database, or turn Notion off.")
    if hook_cfg.enabled and not hook_cfg.url.strip():
        raise ConfigError("The webhook is on but has no URL. Add one, or turn the webhook off.")

    check_closed_jobs = not for_rescore and settings.cleanup.enabled and settings.cleanup.closed
    # Work emails for the source's leads: only in a run that searches the source (as the estimate counts it).
    look_up_emails = use_posts and posts_cfg.max_email_lookups_per_run > 0 and bool(secrets.apify_token)
    needs_http = (
        uses_apify or bool(free) or notion_cfg.enabled or hook_cfg.enabled or check_closed_jobs or look_up_emails
    )
    client = httpx.Client() if needs_http else None
    sources: list[Source] = []
    apify = ApifyClient(secrets.apify_token, client) if client is not None and secrets.apify_token else None
    if apify is not None and uses_apify:
        if use_linkedin:
            sources.append(LinkedInSource(li, apify, cancel))
        if use_indeed:
            sources.append(IndeedSource(ind, apify, cancel))
        sources += [_APIFY_BOARD_SOURCES[n](getattr(settings, n), apify, cancel) for n in boards]
        if use_posts:
            sources.append(LinkedInPostsSource(posts_cfg, post_languages, apify, cancel))
    if client is not None:
        sources += [make(client, cancel) for make in free]
    closed_check = closed_checker(apify, client, cancel) if client is not None and check_closed_jobs else None
    notion = NotionClient(secrets.notion_token or "", client) if client and notion_cfg.enabled else None
    webhook = WebhookOutput(hook_cfg.url.strip(), client) if client and hook_cfg.enabled else None
    return Pipeline(
        settings, secrets, db, profile_md, sources, provider,
        notion=notion, webhook=webhook, on_event=on_event, cancel=cancel, client=client, closed_check=closed_check,
        apify=apify if look_up_emails else None,
    )  # fmt: skip


def closed_checker(apify: ApifyClient | None, client: httpx.Client, cancel: threading.Event) -> ClosedChecker:
    """The real closed-job check: LinkedIn through Apify (when there is a token), job boards directly."""

    def check(rows: list[JobRow], progress: Progress) -> ClosedCheck:
        return check_closed(rows, apify, client, cancel, progress)

    return check


def _free_sources_in_use(s: Settings) -> list[Callable[[httpx.Client, threading.Event], Source]]:
    """Makers for the free sources that are on and have something to search."""
    makers: list[Callable[[httpx.Client, threading.Event], Source]] = []
    if s.builtineurope.enabled and s.builtineurope.queries:
        makers.append(lambda client, cancel: BuiltInEuropeSource(s.builtineurope, client, cancel))
    if s.jobgether.enabled and s.jobgether.queries:
        makers.append(lambda client, cancel: JobgetherSource(s.jobgether, client, cancel))
    if s.remotive.enabled and s.remotive.queries:
        makers.append(lambda client, cancel: RemotiveSource(s.remotive, client, cancel))
    if s.himalayas.enabled and s.himalayas.queries:
        makers.append(lambda client, cancel: HimalayasSource(s.himalayas, client, cancel))
    if s.remoteok.enabled and s.remoteok.queries:
        makers.append(lambda client, cancel: RemoteOkSource(s.remoteok, client, cancel))
    if s.vcboards.enabled and s.vcboards.boards:
        makers.append(lambda client, cancel: VcBoardsSource(s.vcboards, client, cancel))
    if s.careers.enabled and s.careers.pages:
        makers.append(lambda client, cancel: CareerPagesSource(s.careers, client, cancel))
    return makers


def build_app_pipeline(*args, **kwargs) -> Pipeline:
    """What the web app uses: `build_pipeline`, with the sample run paced so its steps can be watched."""
    return build_pipeline(*args, paced=True, **kwargs)

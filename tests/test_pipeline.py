import inspect
import json
import re
import threading
import time
from dataclasses import replace
from datetime import date, datetime, timedelta

import httpx
import pytest
from conftest import make_job

from jobscout._posts import funnel_line
from jobscout.errors import ApifyError, ConfigError, ProviderError
from jobscout.models import POST_SOURCE, JobState, PostReading, ScoreResult, Status
from jobscout.outputs.notion import NotionClient
from jobscout.outputs.webhook import WebhookOutput
from jobscout.emails import EMAIL_ACTOR, EMAIL_MODE
from jobscout.pipeline import COUNT_KEYS, Pipeline, build_pipeline
from jobscout.scoring.providers import FakeProvider
from jobscout.settings import Secrets, Settings
from jobscout.sources import AreaResult, SearchArea, SearchYield
from jobscout.sources.apify import AUTH_MESSAGE, LIMIT_MESSAGE
from jobscout.sources.linkedin_posts import LinkedInPostsSource, languages_for
from jobscout.sources.sample import _DATA as SAMPLE_DATA
from jobscout.sources.sample import (
    SAMPLE_PROFILE,
    SamplePostsSource,
    SampleSource,
    sample_answers,
    sample_post_answers,
    sample_settings,
)

STEPS = ["cleanup", "search", "filter", "score", "save"]
NOTION_API = "https://api.notion.com/v1"
HOOK_URL = "https://hooks.example.com/jobs"
DB_ID = "db-1"
T1 = datetime(2026, 11, 1, 9, 0, 0)
SAMPLE_NEW = 14  # 16 sample postings minus one duplicate and one in an excluded place
SAMPLE_POSTS = 3  # the sample hiring posts: one lead above the minimum, one below, one by an in-house recruiter
SAMPLE_RUN_NEW = SAMPLE_NEW + SAMPLE_POSTS  # what a whole sample run stores to score
SAMPLE_RUN_SCORED = SAMPLE_NEW + SAMPLE_POSTS - 1  # the in-house recruiter's post is set aside, not scored


def no_sleep(_seconds):
    pass


class FakeSource:
    """One search per area; each area returns a preset AreaResult or raises a preset exception."""

    def __init__(self, name, results):
        self.name = name
        self._results = results
        self.calls = []

    def areas(self):
        return [SearchArea(key=k, label=k.split(":", 1)[1], source=self.name, searches=1) for k in self._results]

    def search_area(self, area, window_seconds, progress):
        self.calls.append((area.key, window_seconds))
        progress(0, 1, 0)
        result = self._results[area.key]
        if isinstance(result, BaseException):
            raise result
        progress(1, 1, len(result.jobs))
        return result


class FailingProvider:
    def complete(self, prompt):
        raise ProviderError("The AI provider is down.")


def ok(*jobs, billed=None):
    return AreaResult(jobs=list(jobs), billed=len(jobs) if billed is None else billed, complete=True)


def make_pipeline(db, sources, provider=None, settings=None, **kw):
    return Pipeline(
        settings or Settings(), Secrets(), db, "A fictional profile.", sources,
        provider or FakeProvider(), **kw,
    )  # fmt: skip


def sample_pipeline(db, provider=None, settings=None, **kw):
    cancel = kw.pop("cancel", None) or threading.Event()
    settings = settings or sample_settings()
    return Pipeline(
        settings, Secrets(), db, SAMPLE_PROFILE, [SampleSource(cancel)], provider or FakeProvider(),
        cancel=cancel, **kw,
    )  # fmt: skip


def final_events(events):
    return {e.step: e for e in events if e.status != "running"}


def scored_row(db, job, score=80, status=None, deadline=""):
    db.insert_scraped([job], {job.pk: f"key-{job.pk}"})
    db.save_score(ScoreResult(job.pk, score, "Good match.", [], "", deadline), min_score=70)
    if status:
        db.set_status(job.pk, status)
    return job.pk


# --- sample mode ---


def test_paced_sample_run_pauses_between_steps(db, monkeypatch):
    monkeypatch.setattr("jobscout.sources.sample.PACE_SECONDS", 0.1)
    t0 = time.monotonic()
    summary = build_pipeline(sample_settings(), Secrets(), db, SAMPLE_PROFILE, sample=True, paced=True).run()
    elapsed = time.monotonic() - t0
    assert summary.status == "done" and summary.counts["scored"] == SAMPLE_RUN_SCORED
    # 6 searches (4 for jobs, 2 for posts) and 3 scoring batches (2 for jobs, 1 for posts) wait 0.1 s each, 0.9 s in
    # all. Losing the scoring pauses would give 0.6 s and losing the search pauses 0.3 s, so 0.8 s catches either and
    # leaves 0.1 s of slack for timers that return early.
    assert elapsed >= 0.8


def test_only_the_app_paces_the_sample(db, monkeypatch):
    pace = 0.5  # long enough that any pause shows
    monkeypatch.setattr("jobscout.sources.sample.PACE_SECONDS", pace)
    t0 = time.monotonic()
    build_pipeline(sample_settings(), Secrets(), db, SAMPLE_PROFILE, sample=True).run()  # what the command line runs
    # Nine paced waits would take 9 x pace; five paces is below that and far above what an unpaced run needs.
    assert time.monotonic() - t0 < 5 * pace


def test_the_web_app_builds_paced_sample_runs():
    from jobscout.pipeline import build_app_pipeline
    from jobscout.server.app import create_app
    from jobscout.server.runner import RunManager

    for target in (create_app, RunManager.__init__):
        assert inspect.signature(target).parameters["pipeline_factory"].default is build_app_pipeline


def test_cancel_cuts_a_paced_sample_search_short():
    cancel = threading.Event()
    source = SampleSource(cancel, pace=30.0)
    area = source.areas()[0]
    threading.Timer(0.05, cancel.set).start()
    t0 = time.monotonic()
    result = source.search_area(area, 86400, lambda *_: None)
    assert time.monotonic() - t0 < 5 and not result.complete


def _jobs_prompt():
    return 'Jobs:\n<jobs>\n[{"id": "a", "title": "Engineer", "description": ""}]\n</jobs>'


def test_cancel_cuts_a_paced_scoring_pause_short():
    cancel = threading.Event()
    provider = FakeProvider(delay=30.0, cancel=cancel)
    threading.Timer(0.05, cancel.set).start()
    t0 = time.monotonic()
    out = provider.complete(_jobs_prompt())
    assert time.monotonic() - t0 < 5
    assert '"id": "a"' in out  # the batch still answers; the pipeline stops at its next cancel check


def test_the_sample_provider_gets_the_runs_cancel_event(db, monkeypatch):
    seen = {}

    class Recording(FakeProvider):
        def __init__(self, *args, **kw):
            seen.update(kw)
            super().__init__(*args, **kw)

    monkeypatch.setattr("jobscout.pipeline.FakeProvider", Recording)
    cancel = threading.Event()
    build_pipeline(sample_settings(), Secrets(), db, SAMPLE_PROFILE, sample=True, cancel=cancel)
    assert seen["cancel"] is cancel


def test_sample_run_end_to_end(db):
    events = []
    p = build_pipeline(sample_settings(), Secrets(), db, SAMPLE_PROFILE, sample=True, on_event=events.append)
    s = p.run()
    assert s.status == "done" and s.error is None
    assert [e.step for e in events if e.status == "done"] == ["cleanup", "search", "filter", "score", "save"]
    assert s.counts["duplicates"] == 1 and s.counts["excluded"] == 1
    assert s.counts["kept"] + s.counts["below"] == s.counts["scored"]
    assert set(s.counts) == set(COUNT_KEYS)
    assert s.counts["searched"] == 16 + SAMPLE_POSTS and s.counts["new"] == SAMPLE_RUN_NEW
    assert s.counts["scored"] == SAMPLE_RUN_SCORED
    assert s.cost_usd == 0
    # Every step starts with a running event, and every event is also stored.
    for step in STEPS:
        mine = [e for e in events if e.step == step]
        assert mine[0].status == "running" and mine[-1].status == "done"
    assert db.events(s.run_id) == events
    run = db.runs()[0]
    assert run["status"] == "done" and run["counts"] == s.counts and run["finished_at"]
    fin = final_events(events)
    assert fin["filter"].message == f"{SAMPLE_RUN_NEW} new · 1 duplicate · 1 excluded place"
    assert fin["score"].message == f"{SAMPLE_RUN_NEW} of {SAMPLE_RUN_NEW} scored · 1 post not from the hiring team"
    assert fin["save"].message == f"{s.counts['kept']} kept · 0 sent · 0 failed"
    assert fin["cleanup"].message == "0 archived"
    progress = [e.message for e in events if e.step == "search" and e.status == "running"]
    assert "Europe: 2 of 2 searches · 9 postings so far" in progress
    assert "UK: 2 of 2 searches · 16 postings so far" in progress
    assert "LinkedIn posts, English: 2 of 2 searches · 19 postings so far" in progress


def _eu_08(source, today=None):
    area = next(a for a in source.areas() if a.label == "Europe")
    jobs = source.search_area(area, 86400, lambda *_: None).jobs
    return next(j for j in jobs if j.job_id == "eu-08")


def test_sample_deadline_is_counted_from_today():
    job = _eu_08(SampleSource(threading.Event(), today=date(2030, 3, 1)))
    assert job.description.endswith("\nDeadline: 2030-03-22")
    assert _eu_08(SampleSource(threading.Event())).description.endswith(
        f"\nDeadline: {(date.today() + timedelta(days=21)).isoformat()}"
    )


def test_sample_run_shows_the_deadline_about_three_weeks_out(db):
    build_pipeline(sample_settings(), Secrets(), db, SAMPLE_PROFILE, sample=True).run()
    row = db.get("sample:eu-08")
    assert row.deadline == (date.today() + timedelta(days=21)).isoformat()
    assert row.archived_reason is None


def test_sample_jobs_get_realistic_scores_and_reasons(db):
    build_pipeline(sample_settings(), Secrets(), db, SAMPLE_PROFILE, sample=True).run()
    scored = [r for r in db.jobs_in_state(JobState.KEPT) + db.jobs_in_state(JobState.BELOW_THRESHOLD)]
    assert len(scored) == SAMPLE_RUN_SCORED
    assert all(r.reason and r.reason != "Sample score." for r in scored)
    assert any(r.flags for r in scored) and all(len(r.flags) <= 2 for r in scored)
    assert db.jobs_in_state(JobState.KEPT) and db.jobs_in_state(JobState.BELOW_THRESHOLD)
    first = db.get("sample:eu-01")
    assert first.start_date == (date.today() + timedelta(days=60)).isoformat() and first.score == 91


def test_sample_run_ends_with_one_lead_one_below_and_one_set_aside(db):
    s = build_pipeline(sample_settings(), Secrets(), db, SAMPLE_PROFILE, sample=True).run()
    assert s.status == "done"
    leads = [r for r in db.jobs_in_state(JobState.KEPT) if r.source == POST_SOURCE]
    below = [r for r in db.jobs_in_state(JobState.BELOW_THRESHOLD) if r.source == POST_SOURCE]
    assert [r.title for r in leads] == ["Junior Software Engineer"] and [r.title for r in below] == ["Backend Developer"]
    lead = leads[0]
    assert (lead.company, lead.location, lead.score) == ("Orchard Ledger", "Utrecht, Netherlands", 88)
    assert lead.recruiter_email.endswith(".example") and lead.recruiter_url.startswith("https://example.com/in/")
    assert below[0].score == 52 and below[0].recruiter_email == ""
    assert all(r.recruiter_url.startswith("https://example.com/in/") for r in leads + below)
    aside = [r for r in db.jobs_in_state(JobState.EXCLUDED) if r.source == POST_SOURCE]
    assert len(aside) == 1 and aside[0].reason == "Written by an HR partner who forwards CVs, not by the person you would work for."
    assert s.counts["posts_not_own_team"] == 1 and s.counts["posts_set_aside"] == 0


def test_sample_run_reports_what_each_post_search_found(db):
    events = []
    build_pipeline(sample_settings(), Secrets(), db, SAMPLE_PROFILE, sample=True, on_event=events.append).run()
    data = final_events(events)["score"].data["posts"]
    assert data["found"] == SAMPLE_POSTS and data["scored"] == 2 and data["not_own_team"]["in_house"] == 1
    assert funnel_line(data) == "LinkedIn posts: 3 found, 1 not from the hiring team, 2 scored"
    by_phrase = {e["phrase"]: e for e in data["searches"]}
    assert (by_phrase["Junior software engineer"]["found"], by_phrase["Junior software engineer"]["at_or_above"]) == (2, 1)
    assert (by_phrase["Backend developer"]["found"], by_phrase["Backend developer"]["at_or_above"]) == (1, 0)


def test_sample_run_makes_no_apify_call_and_looks_up_no_email(db, respx_mock):
    settings = sample_settings()
    settings.linkedin_posts.enabled = True
    settings.linkedin_posts.queries = ["Junior software engineer"]
    secrets = Secrets(apify_token="token-for-tests")
    s = build_pipeline(settings, secrets, db, SAMPLE_PROFILE, sample=True).run()
    assert s.status == "done" and s.cost_usd == 0 and s.counts["billed_linkedin_posts"] == 0
    assert s.counts["emails_looked_up"] == 0 and respx_mock.calls.call_count == 0


def test_sample_posts_source_walks_the_real_parsing_path():
    source = SamplePostsSource(threading.Event(), today=date(2026, 12, 9))
    [area] = source.areas()
    assert (source.name, area.label, area.searches) == (POST_SOURCE, "LinkedIn posts, English", 2)
    result = source.search_area(area, 86400, lambda *_: None)
    assert result.billed == 0 and result.complete and result.set_aside == {}
    assert [(y.phrase, y.language, y.found, len(y.passed)) for y in result.searches] == [
        ("Junior software engineer", "en", 2, 2),
        ("Backend developer", "en", 1, 1),
    ]
    first = next(j for j in result.jobs if j.job_id == "7141620384519287301")
    assert (first.title, first.company, first.posted) == ("", "", "2026-12-08")
    assert first.recruiter == "Ines Harkonen" and first.area == "English"
    assert [j.recruiter_email for j in result.jobs] == ["ines.harkonen@orchardledger.example", "", ""]


def test_sample_posts_source_stops_when_cancelled():
    cancel = threading.Event()
    cancel.set()
    source = SamplePostsSource(cancel)
    result = source.search_area(source.areas()[0], 86400, lambda *_: None)
    assert not result.complete and result.jobs == []


def test_every_sample_post_has_its_answer_and_no_personal_data():
    posts = json.loads(SAMPLE_DATA.joinpath("sample_posts.json").read_text(encoding="utf-8"))
    answers = sample_post_answers()
    assert set(answers) == {f"{POST_SOURCE}:{p['id']}" for p in posts} and len(posts) == SAMPLE_POSTS
    assert sorted(a["hirer"] for a in answers.values()) == ["in_house", "own_team", "own_team"]
    for p in posts:
        assert p["item"]["authorLinkedinUrl"].startswith("https://example.com/in/")
        assert p["item"]["postUrl"].startswith("https://example.com/")
        assert p.get("recruiter_email", ".example").endswith(".example")
        assert {"roles", "company", "location", "seniority", "score", "reason"} <= set(p["answer"])
    assert [p["answer"]["score"] >= 70 for p in posts if p["answer"]["hirer"] == "own_team"] == [True, False]


def test_fake_provider_reads_a_post_block():
    prompt = "Posts.\n<posts>\n" + json.dumps([{"id": "linkedin_posts:1", "text": "a"}, {"id": "linkedin_posts:2", "text": "b"}])
    prompt += "\n</posts>"
    provider = FakeProvider(answers={"linkedin_posts:2": {"hirer": "agency", "roles": ["Analyst"], "score": 12}})
    one, two = json.loads(provider.complete(prompt))
    assert (one["id"], one["hirer"], one["roles"]) == ("linkedin_posts:1", "own_team", [])
    assert one["score"] == FakeProvider._title_score("a") and one["reason"] == "Sample score."
    assert (two["hirer"], two["roles"], two["score"]) == ("agency", ["Analyst"], 12)


def test_every_scored_sample_posting_has_its_answer():
    postings = {p["id"]: p for p in json.loads(SAMPLE_DATA.joinpath("sample_jobs.json").read_text(encoding="utf-8"))}
    answers = sample_answers()
    unscored = {"eu-05", "uk-03"}  # in an excluded place, and a duplicate
    assert set(answers) == {f"sample:{i}" for i in postings if i not in unscored}
    for answer in answers.values():
        assert set(answer) == {"score", "reason", "flags", "start_date"}
        assert 0 <= answer["score"] <= 100 and answer["reason"].endswith(".")
        assert len(answer["flags"]) <= 2 and all(len(f) <= 30 for f in answer["flags"])
        assert answer["start_date"] == "" or datetime.strptime(answer["start_date"], "%Y-%m-%d")


def test_sample_duplicate_keeps_the_first_seen(db):
    sample_pipeline(db).run()
    assert db.get("sample:eu-02").state != JobState.DUPLICATE
    assert db.get("sample:uk-03").state == JobState.DUPLICATE
    assert db.get("sample:eu-05").state == JobState.EXCLUDED


def test_second_run_finds_nothing_new(db):
    first = sample_pipeline(db, now=lambda: T1).run()
    assert db.window_start("sample:Europe") == T1 and db.window_start("sample:UK") == T1
    second = sample_pipeline(db, now=lambda: T1 + timedelta(hours=2)).run()
    assert second.status == "done"
    assert second.counts["new"] == 0 and second.counts["scored"] == 0
    assert second.counts["searched"] == first.counts["searched"]  # same postings, all already known
    assert db.window_start("sample:Europe") == T1 + timedelta(hours=2)


def test_window_uses_time_since_last_complete_search(db):
    src = FakeSource("linkedin", {"linkedin:EEA": ok(make_job(job_id="1"))})
    make_pipeline(db, [src], now=lambda: T1).run()
    make_pipeline(db, [src], now=lambda: T1 + timedelta(hours=2)).run()
    make_pipeline(db, [src], now=lambda: T1 + timedelta(hours=3)).run(override_days=7)
    assert [seconds for _, seconds in src.calls] == [15 * 86400, 3 * 3600, 7 * 86400]


def test_short_override_never_commits_a_gap(db):
    t0 = datetime(2026, 10, 1, 9)
    db.commit_window("linkedin:A", t0)
    src = FakeSource("linkedin", {"linkedin:A": ok()})
    later = t0 + timedelta(days=10)
    make_pipeline(db, [src], now=lambda: later).run(override_days=1)
    assert db.window_start("linkedin:A") == t0  # days 1..9 still to search
    make_pipeline(db, [src], now=lambda: later).run(override_days=11)
    assert db.window_start("linkedin:A") == later  # covers the automatic window: committed


def test_short_override_on_a_new_area_does_not_commit(db):
    src = FakeSource("linkedin", {"linkedin:A": ok()})
    make_pipeline(db, [src], now=lambda: T1).run(override_days=1)
    assert db.window_start("linkedin:A") is None


# --- search errors ---


def test_apify_limit_mid_run_keeps_finished_areas(db):
    events = []
    a1, a2 = make_job(job_id="1", title="Product Analyst"), make_job(job_id="2", title="Product Owner")
    a3 = make_job(job_id="3", title="Associate Product Manager")
    limit = ApifyError(LIMIT_MESSAGE, kind="limit")
    linkedin = FakeSource("linkedin", {
        "linkedin:EEA": ok(a1, a2),
        "linkedin:UK": AreaResult(jobs=[a3], billed=1, complete=False, error=limit),
        "linkedin:CH": ok(make_job(job_id="9", title="Never searched")),
    })  # fmt: skip
    indeed = FakeSource("indeed", {"indeed:de": ok(make_job(source="indeed", job_id="x"))})
    s = make_pipeline(db, [linkedin, indeed], now=lambda: T1, on_event=events.append).run()

    assert db.window_start("linkedin:EEA") == T1
    assert db.window_start("linkedin:UK") is None
    assert [k for k, _ in linkedin.calls] == ["linkedin:EEA", "linkedin:UK"] and indeed.calls == []
    assert {db.get(j.pk).state for j in (a1, a2, a3)} <= {JobState.KEPT, JobState.BELOW_THRESHOLD}
    assert s.status == "error" and s.error == LIMIT_MESSAGE
    assert s.counts["billed_linkedin"] == 3 and s.counts["billed_indeed"] == 0
    assert s.cost_usd == pytest.approx(3 * 0.0003)
    fin = final_events(events)
    assert fin["search"].status == "error" and fin["search"].message == LIMIT_MESSAGE
    assert [fin[step].status for step in ["filter", "score", "save"]] == ["done", "done", "done"]
    assert db.runs()[0]["status"] == "error" and db.runs()[0]["error"] == LIMIT_MESSAGE


def test_other_apify_error_marks_area_incomplete_and_continues(db):
    events = []
    src = FakeSource("linkedin", {
        "linkedin:EEA": AreaResult(jobs=[], billed=0, complete=False, error=ApifyError("Apify request failed (HTTP 500).")),
        "linkedin:UK": ok(make_job(job_id="2")),
    })  # fmt: skip
    s = make_pipeline(db, [src], now=lambda: T1, on_event=events.append).run()
    assert db.window_start("linkedin:EEA") is None and db.window_start("linkedin:UK") == T1
    search = final_events(events)["search"]
    assert search.status == "done"
    assert "incomplete" in search.message and "EEA" in search.message
    assert s.status == "done" and s.counts["scored"] == 1


def test_rejected_apify_token_stops_every_area_and_fails_the_search(db):
    events = []
    auth = ApifyError(AUTH_MESSAGE, kind="auth")
    linkedin = FakeSource("linkedin", {
        "linkedin:A": AreaResult([], 0, False, auth),
        "linkedin:B": ok(make_job(job_id="1")),
    })  # fmt: skip
    indeed = FakeSource("indeed", {"indeed:de": ok(make_job(source="indeed", job_id="x"))})
    s = make_pipeline(db, [linkedin, indeed], on_event=events.append).run()
    assert [k for k, _ in linkedin.calls] == ["linkedin:A"] and indeed.calls == []
    assert s.status == "error" and s.error == AUTH_MESSAGE
    fin = final_events(events)
    assert fin["search"].status == "error" and fin["search"].message == AUTH_MESSAGE
    assert [fin[step].status for step in ["filter", "score", "save"]] == ["done"] * 3


def test_an_apify_stop_skips_only_apify_sources(db):
    events = []
    limit = ApifyError("Apify monthly limit reached.", kind="limit")
    linkedin = FakeSource("linkedin", {"linkedin:A": AreaResult([], 0, False, limit)})
    wttj = FakeSource("wttj", {"wttj:IT": ok(make_job(source="wttj", job_id="w"))})
    careers = FakeSource("careers", {"careers:x": ok(make_job(source="careers", job_id="c"))})
    s = make_pipeline(db, [linkedin, wttj, careers], on_event=events.append).run()
    assert wttj.calls == [] and [k for k, _ in careers.calls] == ["careers:x"]
    search = final_events(events)["search"]
    assert search.status == "done" and search.message.endswith("Apify searches stopped: Apify monthly limit reached.")
    assert s.status == "done" and db.get("careers:c") is not None


def test_search_fails_when_no_area_completes(db):
    events = []
    down = ApifyError("Apify request failed (HTTP 500).")
    src = FakeSource("linkedin", {"linkedin:A": AreaResult([], 0, False, down), "linkedin:B": RuntimeError("x")})
    s = make_pipeline(db, [src], on_event=events.append).run()
    fin = final_events(events)
    assert fin["search"].status == "error" and "A (Apify request failed (HTTP 500).)" in fin["search"].message
    assert s.status == "error" and s.error.startswith("No search completed.")
    assert [fin[step].status for step in ["filter", "score", "save"]] == ["done"] * 3


def test_no_searches_configured_still_completes(db):
    events = []
    s = make_pipeline(db, [], on_event=events.append).run()
    search = final_events(events)["search"]
    assert search.status == "skipped" and search.message == "No searches configured"
    assert s.status == "done"
    assert [final_events(events)[step].status for step in ["filter", "score", "save"]] == ["done"] * 3


def test_unexpected_search_exception_marks_only_that_area_incomplete(db):
    events = []
    src = FakeSource("linkedin", {
        "linkedin:EEA": RuntimeError("Something broke"),
        "linkedin:UK": ok(make_job(job_id="2")),
    })  # fmt: skip
    s = make_pipeline(db, [src], on_event=events.append, now=lambda: T1).run()
    fin = final_events(events)
    assert fin["search"].status == "done"
    assert "incomplete" in fin["search"].message and "EEA (The search failed unexpectedly.)" in fin["search"].message
    assert "Something broke" not in fin["search"].message
    assert [fin[step].status for step in ["filter", "score", "save"]] == ["done"] * 3
    assert db.window_start("linkedin:EEA") is None and db.window_start("linkedin:UK") == T1
    assert s.status == "done" and s.counts["scored"] == 1


def test_malformed_actor_item_costs_only_itself(db, respx_mock):
    from jobscout.settings import LinkedInSettings, Region
    from jobscout.sources.apify import ApifyClient
    from jobscout.sources.linkedin import LinkedInSource

    respx_mock.post(url__regex=r".*run-sync.*").respond(200, json=[
        {"id": "1", "title": "PM", "companyName": "A", "location": "X", "link": "u"},
        {"id": "2", "title": {"text": "PM"}, "companyName": "B", "location": "Y", "link": "u"},
    ])  # fmt: skip
    li = LinkedInSettings(keywords=["pm"], regions=[Region(name="UK", geo_id="1")])
    src = LinkedInSource(li, ApifyClient("t", httpx.Client(), sleep=no_sleep), threading.Event())
    s = make_pipeline(db, [src], now=lambda: T1).run()
    assert s.status == "done" and s.counts["searched"] == 2 and s.counts["billed_linkedin"] == 2
    assert db.get("linkedin:1") is not None and db.get("linkedin:2").title == ""
    assert db.window_start("linkedin:UK") == T1  # paid for once, never again


# --- filter ---


def test_filter_drops_jobs_already_seen_and_keeps_first_in_run(db):
    seen = make_job(job_id="old", title="Product Analyst", company="Moorgate Labs", location="Leeds, UK")
    db.insert_scraped([seen], {seen.pk: "product analyst|moorgate labs|leeds"})
    db.save_score(ScoreResult(seen.pk, 20, "No.", [], "", ""), min_score=70)
    again = make_job(job_id="new", title="Product analyst", company="Moorgate Labs", location="Leeds, England")
    # Same posting twice in one run; "b" arrives first and must win although "a" sorts first.
    b = make_job(job_id="b", title="Product Owner", company="Cobble & Kite", location="Edinburgh")
    a = make_job(job_id="a", title="Product Owner", company="Cobble & Kite", location="Edinburgh, Scotland")
    src = FakeSource("linkedin", {"linkedin:UK": ok(again, b, a)})
    s = make_pipeline(db, [src]).run()
    assert db.get(again.pk).state == JobState.DUPLICATE
    assert db.get(a.pk).state == JobState.DUPLICATE and db.get(b.pk).state != JobState.DUPLICATE
    assert s.counts["duplicates"] == 2 and s.counts["new"] == 1


def test_filter_drops_excluded_titles_and_other_languages_before_scoring(db):
    english = "We are looking for a product manager to join our team. You will work with the people who use it. " * 3
    german = "Wir suchen eine Person für unser Team. Du arbeitest mit den Menschen, die das Produkt nutzen. " * 3
    keep = make_job(job_id="keep", title="Product Manager", description=english)
    senior = make_job(job_id="senior", title="Senior Product Manager", description=english)
    other = make_job(job_id="german", title="Produktmanager (m/w/d)", description=german)
    settings = Settings()
    settings.filters.excluded_title_words = ["Senior", "Lead"]
    settings.filters.languages = ["en", "it"]
    events = []
    src = FakeSource("linkedin", {"linkedin:UK": ok(keep, senior, other)})
    s = make_pipeline(db, [src], settings=settings, on_event=events.append).run()
    assert db.get(senior.pk).state == JobState.EXCLUDED and db.get(other.pk).state == JobState.EXCLUDED
    assert db.get(keep.pk).state != JobState.EXCLUDED
    assert s.counts["excluded"] == 2 and s.counts["new"] == 1
    assert final_events(events)["filter"].message == (
        "1 new · 0 duplicates · 0 excluded places · 1 excluded title · 1 in another language"
    )


def test_jobs_waiting_from_an_earlier_run_meet_new_filters(db):
    waiting = make_job(job_id="waiting", title="Head of Product")
    db.insert_scraped([waiting], {waiting.pk: "head of product|fjord labs|oslo"})  # never scored
    settings = Settings()
    settings.filters.excluded_title_words = ["Head"]
    s = make_pipeline(db, [FakeSource("linkedin", {"linkedin:UK": ok()})], settings=settings).run()
    assert db.get(waiting.pk).state == JobState.EXCLUDED and s.counts["excluded"] == 1


def test_a_job_in_an_excluded_place_counts_as_a_place_not_a_title(db):
    both = make_job(job_id="both", title="Senior Product Manager", location="Basel, Switzerland")
    settings = Settings()
    settings.filters.excluded_countries = ["Switzerland"]
    settings.filters.excluded_title_words = ["Senior"]
    events = []
    src = FakeSource("linkedin", {"linkedin:UK": ok(both)})
    make_pipeline(db, [src], settings=settings, on_event=events.append).run()
    assert final_events(events)["filter"].message == "0 new · 0 duplicates · 1 excluded place"


def test_run_log_messages_pluralise(db):
    seen = make_job(job_id="old", title="Product Analyst", company="Moorgate Labs", location="Leeds, UK")
    db.insert_scraped([seen], {seen.pk: "product analyst|moorgate labs|leeds"})
    db.save_score(ScoreResult(seen.pk, 20, "No.", [], "", ""), min_score=70)
    again = make_job(job_id="new", title="Product analyst", company="Moorgate Labs", location="Leeds, England")
    events = []
    make_pipeline(db, [FakeSource("linkedin", {"linkedin:UK": ok(again)})], on_event=events.append).run()
    fin = final_events(events)
    assert fin["search"].message == "1 of 1 search · 1 posting"
    assert fin["filter"].message == "0 new · 1 duplicate · 0 excluded places"
    for event in events:
        for wrong in ("1 duplicates", "1 postings", "1 searches", "1 jobs", "1 places", "1 new places"):
            assert wrong not in event.message


# --- score ---


def test_scoring_failure_leaves_jobs_for_next_run(db):
    events = []
    s1 = sample_pipeline(db, provider=FailingProvider(), on_event=events.append).run()
    assert s1.counts["scored"] == 0 and s1.counts["failed_scoring"] == SAMPLE_NEW
    assert s1.status == "error" and s1.error == "The AI provider is down."
    assert len(db.jobs_in_state(JobState.SCRAPED)) == SAMPLE_NEW
    score = final_events(events)["score"]
    assert score.message.startswith(f"0 of {SAMPLE_NEW} scored · {SAMPLE_NEW} will be retried next run")
    assert "The AI provider is down." in score.message
    # Next run scores them without searching again.
    s2 = make_pipeline(db, [], settings=sample_settings()).run()
    assert s2.counts["scored"] == SAMPLE_NEW and s2.counts["searched"] == 0
    assert db.jobs_in_state(JobState.SCRAPED) == []


def test_max_jobs_per_run_defers_rest(db):
    events = []
    settings = sample_settings()
    settings.scoring.max_jobs_per_run = 5
    s1 = sample_pipeline(db, settings=settings, on_event=events.append).run()
    assert s1.counts["scored"] == 5 and s1.counts["failed_scoring"] == 0
    assert len(db.jobs_in_state(JobState.SCRAPED)) == SAMPLE_NEW - 5
    assert final_events(events)["score"].message == f"5 of 5 scored · {SAMPLE_NEW - 5} will be retried next run"
    s2 = sample_pipeline(db, settings=settings).run()
    assert s2.counts["scored"] == 5
    assert len(db.jobs_in_state(JobState.SCRAPED)) == SAMPLE_NEW - 10


def test_min_score_zero_keeps_all(db):
    settings = sample_settings()
    settings.scoring.min_score = 0
    s = sample_pipeline(db, settings=settings).run()
    assert s.counts["kept"] == s.counts["scored"] == SAMPLE_NEW and s.counts["below"] == 0
    assert len(db.tracked()) == SAMPLE_NEW


def test_rescore_skips_applied(db):
    sample_pipeline(db, provider=FakeProvider(), settings=_keep_all()).run()
    applied, other = [r.pk for r in db.tracked()][:2]
    db.set_status(applied, Status.APPLIED)
    before = db.get(applied).score
    events = []
    rescorer = sample_pipeline(
        db, provider=FakeProvider(scores={applied: 1, other: 99}), settings=_keep_all(), on_event=events.append
    )
    s = rescorer.rescore()
    assert s.status == "done" and s.counts["scored"] == SAMPLE_NEW - 1
    assert db.get(applied).score == before and db.get(other).score == 99
    fin = final_events(events)
    assert [fin[step].status for step in STEPS] == ["skipped", "skipped", "skipped", "done", "done"]
    assert s.counts["searched"] == 0


def test_rescore_scores_only_its_candidates(db):
    """Jobs left unfiltered by a cancelled run are never scored by a re-score."""
    cancel = threading.Event()

    def on_event(ev):
        if ev.step == "search" and ev.status == "running" and ev.message.startswith("UK: 2 of 2"):
            cancel.set()

    assert sample_pipeline(db, settings=_keep_all(), cancel=cancel, on_event=on_event).run().status == "cancelled"
    assert len(db.jobs_in_state(JobState.SCRAPED)) == 16
    s = make_pipeline(db, [], settings=_keep_all()).rescore()
    assert s.status == "done" and s.counts["scored"] == 0
    assert db.get("sample:eu-05").state == JobState.SCRAPED  # excluded place: never scored
    assert db.get("sample:uk-03").state == JobState.SCRAPED  # duplicate: never scored
    # The next normal run filters them as usual.
    make_pipeline(db, [], settings=_keep_all()).run()
    assert db.get("sample:eu-05").state == JobState.EXCLUDED
    assert db.get("sample:uk-03").state == JobState.DUPLICATE


def test_failed_rescore_keeps_previous_scores(db):
    sample_pipeline(db).run()
    before = {r.pk: (r.state, r.score) for r in db.tracked()}
    s = make_pipeline(db, [], provider=FailingProvider(), settings=sample_settings()).rescore()
    assert s.status == "error" and s.error == "The AI provider is down."
    assert {r.pk: (r.state, r.score) for r in db.tracked()} == before
    assert db.jobs_in_state(JobState.SCRAPED) == []


def test_rescore_redelivers_kept_jobs_and_archives_dropped_pages(db, respx_mock):
    keep = scored_row(db, make_job(job_id="1"))
    drop = scored_row(db, make_job(job_id="2", title="Other role"))
    for pk, page in ((keep, "page-1"), (drop, "page-2")):
        db.mark_delivery(pk, "notion", "delivered", external_id=page, pushed_status=Status.TO_REVIEW)
        db.mark_delivery(pk, "webhook", "delivered", pushed_status=Status.TO_REVIEW)
    respx_mock.post(f"{NOTION_API}/databases/{DB_ID}/query").respond(
        200, json={"results": [_notion_page("page-1", "To review"), _notion_page("page-2", "To review")],
                   "has_more": False},
    )  # fmt: skip
    update = respx_mock.patch(f"{NOTION_API}/pages/page-1").respond(200, json={"id": "page-1"})
    archive = respx_mock.patch(f"{NOTION_API}/pages/page-2").respond(200, json={"id": "page-2"})
    hook = respx_mock.post(HOOK_URL).respond(200)
    s = make_pipeline(
        db, [], provider=FakeProvider(scores={keep: 95, drop: 10}), settings=_notion_settings(),
        notion=NotionClient("tok", httpx.Client(), sleep=no_sleep),
        webhook=WebhookOutput(HOOK_URL, httpx.Client(), sleep=no_sleep),
    ).rescore()  # fmt: skip

    assert s.status == "done" and s.counts["delivered"] == 2
    props = json.loads(update.calls[0].request.content)["properties"]
    assert props["Fit Score"] == {"number": 95} and props["Status"]["select"]["name"] == "To review"
    assert json.loads(archive.calls[0].request.content) == {"archived": True}
    assert hook.call_count == 1 and json.loads(hook.calls[0].request.content)["id"] == keep
    assert db.get_delivery(keep, "notion")["state"] == "delivered"
    assert db.get_delivery(drop, "notion")["external_id"] is None  # a new page if it comes back
    assert db.get(drop).state == JobState.BELOW_THRESHOLD


def _keep_all():
    settings = sample_settings()
    settings.scoring.min_score = 0
    return settings


# --- cancel ---


def test_cancel_skips_remaining_steps(db):
    cancel = threading.Event()
    events = []

    def on_event(ev):
        events.append(ev)
        if ev.step == "search" and ev.status == "running" and "1 of 2" in ev.message:
            cancel.set()

    s = sample_pipeline(db, cancel=cancel, on_event=on_event, now=lambda: T1).run()
    assert s.status == "cancelled"
    fin = final_events(events)
    assert fin["cleanup"].status == "done"
    assert [fin[step].status for step in ["search", "filter", "score", "save"]] == ["skipped"] * 4
    assert fin["search"].message.startswith("Cancelled")
    assert db.window_start("sample:Europe") is None
    assert db.jobs_in_state(JobState.SCRAPED)  # what was found is kept for the next run
    assert db.runs()[0]["status"] == "cancelled"


def test_cancel_before_start_skips_everything(db):
    cancel = threading.Event()
    cancel.set()
    events = []
    s = sample_pipeline(db, cancel=cancel, on_event=events.append).run()
    assert s.status == "cancelled"
    assert [e.status for e in events] == ["skipped"] * 5


# --- outputs ---


def test_webhook_failure_retried_next_run(db, respx_mock):
    route = respx_mock.post(HOOK_URL)
    route.side_effect = [httpx.Response(500)] * 3 + [httpx.Response(200)]
    hook = WebhookOutput(HOOK_URL, httpx.Client(), sleep=no_sleep)
    src = FakeSource("linkedin", {"linkedin:EEA": ok(make_job(job_id="1"))})
    events = []
    s1 = make_pipeline(db, [src], provider=FakeProvider(scores={"linkedin:1": 90}), webhook=hook,
                       on_event=events.append).run()  # fmt: skip
    assert s1.status == "done"
    assert s1.counts["delivered"] == 0 and s1.counts["delivery_failed"] == 1
    assert final_events(events)["save"].message == "1 kept · 0 sent · 1 failed"
    failed = db.get_delivery("linkedin:1", "webhook")
    assert failed["state"] == "failed" and failed["error"] == "The webhook returned HTTP 500."

    s2 = make_pipeline(db, [], webhook=hook).run()
    assert s2.counts["delivered"] == 1 and s2.counts["delivery_failed"] == 0
    assert route.call_count == 4
    assert json.loads(route.calls[-1].request.content)["id"] == "linkedin:1"
    delivered = db.get_delivery("linkedin:1", "webhook")
    assert delivered["state"] == "delivered" and delivered["pushed_status"] == "to_review"
    # Delivered once: a third run sends nothing.
    assert make_pipeline(db, [], webhook=hook).run().counts["delivered"] == 0


def test_webhook_gets_each_job_once(db, respx_mock):
    route = respx_mock.post(HOOK_URL).respond(200)
    hook = WebhookOutput(HOOK_URL, httpx.Client(), sleep=no_sleep)
    pk = scored_row(db, make_job(job_id="1"))
    assert make_pipeline(db, [], webhook=hook).run().counts["delivered"] == 1
    db.set_status(pk, Status.INTERESTED)
    assert make_pipeline(db, [], webhook=hook).run().counts["delivered"] == 0
    assert route.call_count == 1


def test_save_time_dedup_safety_net(db, respx_mock):
    route = respx_mock.post(HOOK_URL).respond(200)
    first, second = make_job(job_id="1"), make_job(job_id="2")
    db.insert_scraped([first, second], {first.pk: "same|key|city", second.pk: "same|key|city"})
    for job in (first, second):
        db.save_score(ScoreResult(job.pk, 90, "Good.", [], "", ""), min_score=70)
    s = make_pipeline(db, [], webhook=WebhookOutput(HOOK_URL, httpx.Client(), sleep=no_sleep)).run()
    assert db.get(first.pk).state == JobState.KEPT and db.get(second.pk).state == JobState.DUPLICATE
    assert s.counts["delivered"] == 1 and route.call_count == 1
    assert s.counts["duplicates"] == 1


def _notion_settings():
    settings = Settings()
    settings.outputs.notion.enabled = True
    settings.outputs.notion.database_id = DB_ID
    return settings


def _notion_page(page_id, label):
    return {
        "id": page_id,
        "last_edited_time": "2026-11-01T08:00:00.000Z",
        "properties": {"Status": {"select": {"name": label}}},
    }


def test_notion_status_readback_wins_and_prevents_archive(db, respx_mock):
    past = "2026-01-15"
    applied = scored_row(db, make_job(job_id="1"), deadline=past)
    stale = scored_row(db, make_job(job_id="2", title="Other role"), deadline=past)
    db.mark_delivery(applied, "notion", "delivered", external_id="page-1", pushed_status=Status.TO_REVIEW)
    db.mark_delivery(stale, "notion", "delivered", external_id="page-2", pushed_status=Status.TO_REVIEW)
    respx_mock.post(f"{NOTION_API}/databases/{DB_ID}/query").respond(
        200, json={"results": [_notion_page("page-1", "Applied"), _notion_page("page-2", "To review")],
                   "has_more": False},
    )  # fmt: skip
    archive = respx_mock.patch(f"{NOTION_API}/pages/page-2").respond(200, json={"id": "page-2"})
    events = []
    notion = NotionClient("tok", httpx.Client(), sleep=no_sleep)
    s = make_pipeline(db, [], settings=_notion_settings(), notion=notion, on_event=events.append,
                      now=lambda: T1).run()  # fmt: skip

    row = db.get(applied)
    assert row.status == Status.APPLIED and row.archived_reason is None
    assert db.get_delivery(applied, "notion")["pushed_status"] == "applied"
    assert db.get(stale).archived_reason.startswith("deadline passed")
    assert json.loads(archive.calls[0].request.content) == {"archived": True}
    assert s.counts["archived"] == 1
    assert final_events(events)["cleanup"].message == "1 archived · 1 status change from Notion"
    assert s.counts["delivered"] == 0  # Notion already shows the status: nothing to push


def test_readback_keeps_a_failed_redelivery_pending(db, respx_mock):
    pk = scored_row(db, make_job(job_id="1"), score=95)  # re-scored; the push of the new score failed
    db.mark_delivery(pk, "notion", "failed", external_id="page-1", error="Notion is down.",
                     pushed_status=Status.TO_REVIEW)  # fmt: skip
    respx_mock.post(f"{NOTION_API}/databases/{DB_ID}/query").respond(
        200, json={"results": [_notion_page("page-1", "Interested")], "has_more": False}
    )
    update = respx_mock.patch(f"{NOTION_API}/pages/page-1").respond(200, json={"id": "page-1"})
    notion = NotionClient("tok", httpx.Client(), sleep=no_sleep)
    s = make_pipeline(db, [], settings=_notion_settings(), notion=notion).run()

    assert db.get(pk).status == Status.INTERESTED  # Notion's edit still wins
    assert s.counts["delivered"] == 1 and update.call_count == 1  # and the new score is pushed anyway
    d = db.get_delivery(pk, "notion")
    assert d["state"] == "delivered" and d["external_id"] == "page-1" and d["pushed_status"] == "interested"


def test_readback_keeps_pending_state_and_page_id(db, respx_mock):
    pk = scored_row(db, make_job(job_id="1"))
    db.mark_delivery(pk, "notion", "pending", external_id="page-1", pushed_status=Status.TO_REVIEW)
    respx_mock.post(f"{NOTION_API}/databases/{DB_ID}/query").respond(
        200, json={"results": [_notion_page("page-1", "Applied")], "has_more": False}
    )
    notion = NotionClient("tok", httpx.Client(), sleep=no_sleep)
    from jobscout import _output_sync as sync

    assert sync.read_back_notion_statuses(db, notion, DB_ID) == 1
    d = db.get_delivery(pk, "notion")
    assert d["state"] == "pending" and d["external_id"] == "page-1" and d["pushed_status"] == "applied"
    assert db.get(pk).status == Status.APPLIED


def test_notion_save_creates_then_updates_pages(db, respx_mock):
    pk = scored_row(db, make_job(job_id="1"))
    query = respx_mock.post(f"{NOTION_API}/databases/{DB_ID}/query")
    query.side_effect = [
        httpx.Response(200, json={"results": [], "has_more": False}),
        httpx.Response(200, json={"results": [_notion_page("page-1", "To review")], "has_more": False}),
    ]
    create = respx_mock.post(f"{NOTION_API}/pages").respond(200, json={"id": "page-1"})
    update = respx_mock.patch(f"{NOTION_API}/pages/page-1").respond(200, json={"id": "page-1"})
    notion = NotionClient("tok", httpx.Client(), sleep=no_sleep)

    s1 = make_pipeline(db, [], settings=_notion_settings(), notion=notion).run()
    assert s1.counts["delivered"] == 1 and create.call_count == 1
    assert db.get_delivery(pk, "notion")["external_id"] == "page-1"

    db.set_status(pk, Status.INTERESTED)  # changed in the app: pushed to Notion
    s2 = make_pipeline(db, [], settings=_notion_settings(), notion=notion).run()
    assert s2.counts["delivered"] == 1 and create.call_count == 1 and update.call_count == 1
    sent = json.loads(update.calls[0].request.content)
    assert sent["properties"]["Status"]["select"]["name"] == "Interested"
    assert db.get(pk).status == Status.INTERESTED
    assert db.get_delivery(pk, "notion")["pushed_status"] == "interested"


def test_notion_failure_keeps_page_id_and_never_stops_the_step(db, respx_mock):
    pk = scored_row(db, make_job(job_id="1"))
    db.mark_delivery(pk, "notion", "delivered", external_id="page-1", pushed_status=Status.TO_REVIEW)
    db.set_status(pk, Status.INTERESTED)
    respx_mock.post(f"{NOTION_API}/databases/{DB_ID}/query").respond(
        200, json={"results": [_notion_page("page-1", "To review")], "has_more": False}
    )
    respx_mock.patch(f"{NOTION_API}/pages/page-1").respond(404)
    notion = NotionClient("tok", httpx.Client(), sleep=no_sleep)
    s = make_pipeline(db, [], settings=_notion_settings(), notion=notion).run()
    assert s.status == "done" and s.counts["delivery_failed"] == 1
    d = db.get_delivery(pk, "notion")
    assert d["state"] == "failed" and d["external_id"] == "page-1" and d["pushed_status"] == "to_review"
    assert "Notion" in d["error"]
    assert db.get(pk).status == Status.INTERESTED  # the app's change is not undone by the read-back


def test_csv_auto_export(db, jobscout_home):
    settings = sample_settings()
    settings.outputs.csv.enabled = True
    sample_pipeline(db, settings=settings).run()
    text = (jobscout_home / "jobs.csv").read_text(encoding="utf-8-sig")
    assert text.startswith("Fit score,Title")
    assert len(text.strip().splitlines()) == 1 + len(db.tracked())


# --- robustness ---


def test_raising_listener_never_loses_paid_jobs(db):
    def on_event(ev):
        if ev.step == "search" and ev.status == "running":
            raise RuntimeError("listener broke")

    s = sample_pipeline(db, on_event=on_event, now=lambda: T1).run()
    assert s.status == "done" and s.counts["searched"] == 16
    assert db.window_start("sample:Europe") == T1 and db.window_start("sample:UK") == T1
    assert any(e.step == "search" and e.status == "running" for e in db.events(s.run_id))


class Escape(BaseException):
    """Not an Exception: escapes the per-step handler, like KeyboardInterrupt."""


def test_escaping_exception_still_closes_every_step(db):
    events = []
    src = FakeSource("linkedin", {"linkedin:EEA": Escape()})
    with pytest.raises(Escape):
        make_pipeline(db, [src], on_event=events.append).run()
    fin = final_events(events)
    assert fin["cleanup"].status == "done"
    assert fin["search"].status == "error" and fin["search"].message == "The run stopped unexpectedly."
    assert [fin[step].status for step in ["filter", "score", "save"]] == ["skipped"] * 3
    run = db.runs()[0]
    assert run["status"] == "error" and run["finished_at"]


def test_sample_passed_deadline_is_archived_next_run(db):
    first_day = datetime.now()  # SampleSource counts its deadlines from the real today
    deadline = (first_day + timedelta(days=21)).date().isoformat()
    sample_pipeline(db, settings=_keep_all(), now=lambda: first_day).run()
    assert db.get("sample:eu-08").deadline == deadline
    assert db.get("sample:eu-08").archived_reason is None
    later = first_day + timedelta(days=22)
    s = sample_pipeline(db, settings=_keep_all(), now=lambda: later).run()
    assert db.get("sample:eu-08").archived_reason == f"deadline passed ({deadline})"
    assert s.counts["archived"] == 1


# --- build_pipeline ---


def test_missing_key_fails_before_spending(db, respx_mock):
    s = sample_settings()
    s.scoring.provider = "openai"
    with pytest.raises(ConfigError, match="OpenAI"):
        build_pipeline(s, Secrets(apify_token="t"), db, "p", sample=False)
    assert not respx_mock.calls and db.runs() == []


def test_build_pipeline_validates_keys_and_outputs(db):
    s = sample_settings()
    s.scoring.provider = "ollama"
    with pytest.raises(ConfigError, match="Apify"):
        build_pipeline(s, Secrets(), db, "p")
    s.scoring.provider = "openai"
    with pytest.raises(ConfigError, match="OpenAI"):
        build_pipeline(s, Secrets(apify_token="t"), db, "p")
    s.scoring.provider = "ollama"
    s.outputs.notion.enabled = True
    with pytest.raises(ConfigError, match="Notion"):
        build_pipeline(s, Secrets(apify_token="t", notion_token="n"), db, "p")
    s.outputs.notion.enabled = False
    s.outputs.webhook.enabled = True
    with pytest.raises(ConfigError, match="webhook"):
        build_pipeline(s, Secrets(apify_token="t"), db, "p")
    assert db.runs() == []


def test_fake_ai_is_only_for_sample_mode(db):
    s = sample_settings()  # provider "fake"
    with pytest.raises(ConfigError, match=r"Pick an AI provider first\."):
        build_pipeline(s, Secrets(apify_token="t"), db, "p")
    with build_pipeline(s, Secrets(), db, SAMPLE_PROFILE, sample=True) as p:
        assert p.run().status == "done"


def test_rescore_pipeline_needs_no_apify_token(db):
    s = sample_settings()
    s.scoring.provider = "ollama"
    with pytest.raises(ConfigError, match="Apify"):
        build_pipeline(s, Secrets(), db, "p")
    with build_pipeline(s, Secrets(), db, "p", for_rescore=True) as p:
        assert p._sources == []


def test_free_sources_need_no_apify_token(db):
    s = Settings()
    s.linkedin.enabled = False
    s.scoring.provider = "ollama"
    s.careers.enabled = True
    s.careers.pages = ["https://jobs.ashbyhq.com/example-labs"]
    s.builtineurope.enabled = True
    s.builtineurope.queries = ["AI engineer"]
    s.vcboards.enabled = True  # no boards: skipped
    with build_pipeline(s, Secrets(), db, "p") as p:
        assert [src.name for src in p._sources] == ["builtineurope", "careers"]


def test_where_to_search_reaches_each_source_in_its_own_format(db):
    s = Settings(startup_places=["it", "remote"])
    s.linkedin.enabled = False
    s.scoring.provider = "ollama"
    s.careers.enabled = True
    s.careers.pages = ["https://jobs.ashbyhq.com/example-labs"]
    s.wttj.enabled = True
    s.wttj.queries = ["AI engineer"]
    with build_pipeline(s, Secrets(apify_token="t"), db, "p") as p:
        by_name = {src.name: src for src in p._sources}
        assert by_name["careers"]._settings.locations == []  # career pages filter by their own places only
        assert [a.label for a in by_name["wttj"].areas()] == ["IT", "Remote"]


def test_apify_boards_need_the_apify_token(db):
    s = Settings()
    s.linkedin.enabled = False
    s.scoring.provider = "ollama"
    s.wttj.enabled = True
    s.wttj.queries = ["AI engineer"]
    s.yc.enabled = True  # no queries: skipped
    with pytest.raises(ConfigError, match="Apify"):
        build_pipeline(s, Secrets(), db, "p")
    with build_pipeline(s, Secrets(apify_token="t"), db, "p") as p:
        assert [src.name for src in p._sources] == ["wttj"]


def test_sources_with_only_the_shared_searches_run(db):
    s = Settings(startup_queries=["AI engineer"])
    s.linkedin.enabled = False
    s.scoring.provider = "ollama"
    s.builtineurope.enabled = True
    s.jobgether.enabled = True
    s.careers.enabled = True  # no pages: skipped, and never given the shared searches
    with build_pipeline(s, Secrets(), db, "p") as p:
        by_name = {src.name: src for src in p._sources}
        assert list(by_name) == ["builtineurope", "jobgether"]
        assert by_name["jobgether"]._settings.queries == ["AI engineer"]


def test_the_remote_job_boards_run_free_with_the_shared_searches(db):
    s = Settings(startup_queries=["Product Manager"], startup_places=["it"])
    s.linkedin.enabled = False
    s.scoring.provider = "ollama"
    s.remotive.enabled = s.himalayas.enabled = s.remoteok.enabled = True
    with build_pipeline(s, Secrets(), db, "p") as p:  # no Apify token needed
        by_name = {src.name: src for src in p._sources}
        assert list(by_name) == ["remotive", "himalayas", "remoteok"]
        assert by_name["himalayas"]._settings.countries == ["IT"]
        assert all(src._settings.queries == ["Product Manager"] for src in by_name.values())
    s.startup_queries = []
    with build_pipeline(s, Secrets(), db, "p") as p:  # on, but nothing to search
        assert p._sources == []


def test_an_apify_board_with_only_the_shared_searches_needs_the_token(db):
    s = Settings(startup_queries=["AI engineer"])
    s.linkedin.enabled = False
    s.scoring.provider = "ollama"
    s.yc.enabled = True
    with pytest.raises(ConfigError, match="Apify"):
        build_pipeline(s, Secrets(), db, "p")
    with build_pipeline(s, Secrets(apify_token="t"), db, "p") as p:
        assert [src.name for src in p._sources] == ["yc"]


def test_enabled_source_with_nothing_to_search_is_skipped(db):
    s = Settings()  # LinkedIn on by default, with no keywords or regions
    s.scoring.provider = "ollama"  # needs no key; nothing is scored
    events = []
    with build_pipeline(s, Secrets(), db, "p", on_event=events.append) as p:
        summary = p.run()
    assert summary.status == "done"
    assert final_events(events)["search"].message == "No searches configured"


def test_sample_mode_needs_no_keys_and_sends_nowhere(db):
    s = sample_settings()
    s.scoring.provider = "openai"
    s.outputs.webhook.enabled = True
    s.outputs.webhook.url = HOOK_URL
    with build_pipeline(s, Secrets(), db, SAMPLE_PROFILE, sample=True) as p:
        summary = p.run()
    assert summary.status == "done"
    assert summary.counts["delivered"] == summary.counts["delivery_failed"] == 0


def test_scores_are_saved_per_batch(db):
    """A failure on a later batch never loses the scores already paid for."""

    class Boom:
        calls = 0

        def complete(self, prompt):
            Boom.calls += 1
            if Boom.calls == 3:
                raise RuntimeError("unexpected")
            return FakeProvider().complete(prompt)

    jobs = [make_job(job_id=str(i), title=f"T{i}") for i in range(30)]
    db.insert_scraped(jobs, {j.pk: j.pk for j in jobs})
    settings = Settings()
    settings.scoring.batch_size = 10
    s = make_pipeline(db, [], Boom(), settings=settings).run()
    assert s.counts["scored"] == 20 and s.counts["failed_scoring"] == 10
    assert len(db.jobs_in_state(JobState.SCRAPED)) == 10
    assert s.status == "done"  # some jobs scored: the step does not fail


def test_scores_survive_a_run_killed_mid_scoring(db):
    class KilledOnSecondBatch:
        calls = 0

        def complete(self, prompt):
            KilledOnSecondBatch.calls += 1
            if KilledOnSecondBatch.calls == 2:
                raise Escape()
            return FakeProvider().complete(prompt)

    jobs = [make_job(job_id=str(i), title=f"T{i}") for i in range(20)]
    db.insert_scraped(jobs, {j.pk: j.pk for j in jobs})
    settings = Settings()
    settings.scoring.batch_size = 10
    with pytest.raises(Escape):
        make_pipeline(db, [], KilledOnSecondBatch(), settings=settings).run()
    assert len(db.jobs_in_state(JobState.SCRAPED)) == 10  # the first batch is safe


def test_rescore_reads_notion_statuses_first(db, respx_mock):
    """A job marked Applied in Notion before a re-score is never re-scored nor pushed back to To review."""
    pk = scored_row(db, make_job(job_id="1"), score=80)
    db.mark_delivery(pk, "notion", "delivered", external_id="page-1", pushed_status=Status.TO_REVIEW)
    respx_mock.post(f"{NOTION_API}/databases/{DB_ID}/query").respond(
        200, json={"results": [_notion_page("page-1", "Applied")], "has_more": False}
    )
    page = respx_mock.patch(f"{NOTION_API}/pages/page-1").respond(200, json={"id": "page-1"})
    notion = NotionClient("tok", httpx.Client(), sleep=no_sleep)
    s = make_pipeline(db, [], FakeProvider({pk: 85}), settings=_notion_settings(), notion=notion).rescore()
    assert s.status == "done" and s.counts["scored"] == 0
    assert not page.called
    row = db.get(pk)
    assert row.status == Status.APPLIED and row.score == 80
    assert db.get_delivery(pk, "notion")["pushed_status"] == "applied"


def test_rescore_pushes_nothing_to_notion_when_statuses_cant_be_read(db, respx_mock):
    pk = scored_row(db, make_job(job_id="1"), score=80)
    db.mark_delivery(pk, "notion", "delivered", external_id="page-1", pushed_status=Status.TO_REVIEW)
    db.mark_delivery(pk, "webhook", "delivered", pushed_status=Status.TO_REVIEW)
    respx_mock.post(f"{NOTION_API}/databases/{DB_ID}/query").respond(500)
    page = respx_mock.patch(f"{NOTION_API}/pages/page-1").respond(200, json={"id": "page-1"})
    hook = respx_mock.post(HOOK_URL).respond(200)
    events = []
    s = make_pipeline(
        db, [], FakeProvider({pk: 95}), settings=_notion_settings(), on_event=events.append,
        notion=NotionClient("tok", httpx.Client(), sleep=no_sleep),
        webhook=WebhookOutput(HOOK_URL, httpx.Client(), sleep=no_sleep),
    ).rescore()  # fmt: skip
    assert s.counts["scored"] == 1 and db.get(pk).score == 95
    assert not page.called and hook.call_count == 1  # other outputs are unaffected
    assert db.get_delivery(pk, "notion")["state"] == "pending"  # pushed after the next read-back
    assert "Notion not updated" in final_events(events)["score"].message


def test_rescore_never_touches_jobs_the_user_acted_on(db):
    acted = {
        status: scored_row(db, make_job(job_id=status.value, title=status.value), score=80, status=status)
        for status in (Status.INTERESTED, Status.NOT_INTERESTED, Status.REJECTED, Status.APPLIED)
    }
    review = scored_row(db, make_job(job_id="r", title="Review me"), score=80)
    below = scored_row(db, make_job(job_id="b", title="Below"), score=10)
    scores = {pk: 5 for pk in acted.values()} | {review: 99, below: 99}
    s = make_pipeline(db, [], FakeProvider(scores)).rescore()
    assert s.counts["scored"] == 2
    assert all(db.get(pk).score == 80 and db.get(pk).state == JobState.KEPT for pk in acted.values())
    assert db.get(review).score == 99 and db.get(below).state == JobState.KEPT


def test_restored_job_stays_restored_until_its_status_changes(db):
    pk = scored_row(db, make_job(job_id="1"), deadline="2020-01-01")
    make_pipeline(db, []).run()
    assert db.get(pk).archived_reason
    db.restore(pk)
    make_pipeline(db, []).run()
    assert db.get(pk).archived_reason is None
    db.set_status(pk, Status.INTERESTED)
    make_pipeline(db, []).run()
    assert db.get(pk).archived_reason == "deadline passed (2020-01-01)"


def test_restored_job_gets_a_new_notion_page(db, respx_mock):
    pk = scored_row(db, make_job(job_id="1"), deadline="2020-01-01")
    db.mark_delivery(pk, "notion", "delivered", external_id="page-1", pushed_status=Status.TO_REVIEW)
    respx_mock.post(f"{NOTION_API}/databases/{DB_ID}/query").respond(
        200, json={"results": [_notion_page("page-1", "To review")], "has_more": False}
    )
    archive = respx_mock.patch(f"{NOTION_API}/pages/page-1").respond(200, json={"id": "page-1"})
    create = respx_mock.post(f"{NOTION_API}/pages").respond(200, json={"id": "page-2"})
    notion = NotionClient("tok", httpx.Client(), sleep=no_sleep)
    make_pipeline(db, [], settings=_notion_settings(), notion=notion).run()
    assert archive.call_count == 1
    d = db.get_delivery(pk, "notion")
    assert d["state"] == "pending" and d["external_id"] is None
    db.restore(pk)
    make_pipeline(db, [], settings=_notion_settings(), notion=notion).run()
    assert create.call_count == 1 and db.get_delivery(pk, "notion")["external_id"] == "page-2"


def test_cleanup_archives_notion_pages_of_jobs_archived_elsewhere_and_retries_failures(db, respx_mock):
    """A job archived by `jobscout cleanup` (local only), or whose page archive failed, loses its page next run."""
    local = scored_row(db, make_job(job_id="1"))
    db.archive(local, "deadline passed (2020-01-01)")
    failed = scored_row(db, make_job(job_id="2", title="Other"))
    db.archive(failed, "deadline passed (2020-01-01)")
    db.mark_delivery(local, "notion", "delivered", external_id="page-1", pushed_status=Status.TO_REVIEW)
    db.mark_delivery(failed, "notion", "failed", external_id="page-2", error="Couldn't archive the Notion page.",
                     pushed_status=Status.TO_REVIEW)  # fmt: skip
    respx_mock.post(f"{NOTION_API}/databases/{DB_ID}/query").respond(200, json={"results": [], "has_more": False})
    pages = [respx_mock.patch(f"{NOTION_API}/pages/page-{n}").respond(200, json={}) for n in (1, 2)]
    events = []
    notion = NotionClient("tok", httpx.Client(), sleep=no_sleep)
    s = make_pipeline(db, [], settings=_notion_settings(), notion=notion, on_event=events.append).run()
    assert [p.call_count for p in pages] == [1, 1]
    assert all(json.loads(p.calls[0].request.content) == {"archived": True} for p in pages)
    assert s.counts["archived"] == 0 and final_events(events)["cleanup"].message == "0 archived"
    assert db.get_delivery(local, "notion")["external_id"] is None


def test_job_marked_applied_in_notion_after_a_local_archive_is_restored(db, respx_mock):
    pk = scored_row(db, make_job(job_id="1"))
    db.archive(pk, "posted 2026-01-01, over 60 days ago")
    db.mark_delivery(pk, "notion", "delivered", external_id="page-1", pushed_status=Status.TO_REVIEW)
    respx_mock.post(f"{NOTION_API}/databases/{DB_ID}/query").respond(
        200, json={"results": [_notion_page("page-1", "Applied")], "has_more": False}
    )
    page = respx_mock.patch(f"{NOTION_API}/pages/page-1").respond(200, json={})
    notion = NotionClient("tok", httpx.Client(), sleep=no_sleep)
    make_pipeline(db, [], settings=_notion_settings(), notion=notion).run()
    row = db.get(pk)
    assert row.status == Status.APPLIED and row.archived_reason is None
    assert not page.called


def test_every_ai_call_keeps_the_run_alive(db, monkeypatch):
    beats = []
    monkeypatch.setattr(db, "heartbeat", lambda run_id: beats.append(run_id))
    jobs = [make_job(job_id=str(i), title=f"T{i}") for i in range(3)]
    db.insert_scraped(jobs, {j.pk: j.pk for j in jobs})
    settings = Settings()
    settings.scoring.batch_size = 1
    s = make_pipeline(db, [], settings=settings).run()
    assert beats == [s.run_id] * 3


def _same_key_pair(db, first_kw=None, second_kw=None):
    first, second = make_job(job_id="1"), make_job(job_id="2")
    db.insert_scraped([first, second], {first.pk: "same|key|city", second.pk: "same|key|city"})
    for job in (first, second):
        db.save_score(ScoreResult(job.pk, 90, "Good.", [], "", ""), min_score=70)
    return first.pk, second.pk


def test_save_dedup_keeps_a_delivered_duplicate(db):
    first, second = _same_key_pair(db)
    db.mark_delivery(second, "notion", "delivered", external_id="page-2", pushed_status=Status.TO_REVIEW)
    s = make_pipeline(db, []).run()
    assert db.get(first).state == JobState.DUPLICATE and db.get(second).state == JobState.KEPT
    assert s.counts["duplicates"] == 1


def test_save_dedup_never_demotes_a_job_the_user_acted_on(db):
    first, second = _same_key_pair(db)
    db.set_status(second, Status.INTERESTED)
    make_pipeline(db, []).run()
    assert db.get(first).state == JobState.DUPLICATE and db.get(second).state == JobState.KEPT
    db.set_state(first, JobState.KEPT)
    db.set_status(first, Status.APPLIED)
    make_pipeline(db, []).run()
    assert db.get(first).state == db.get(second).state == JobState.KEPT  # both acted on: both stay


def test_changing_min_score_relabels_stored_scores(db, respx_mock):
    low = scored_row(db, make_job(job_id="1", title="Low"), score=60)
    mid = scored_row(db, make_job(job_id="2", title="Mid"), score=75)
    liked = scored_row(db, make_job(job_id="3", title="Liked"), score=75, status=Status.INTERESTED)
    assert db.get(low).state == JobState.BELOW_THRESHOLD
    hook = respx_mock.post(HOOK_URL).respond(200)
    settings = Settings()
    settings.scoring.min_score = 50
    s = make_pipeline(db, [], settings=settings, webhook=WebhookOutput(HOOK_URL, httpx.Client(), sleep=no_sleep)).run()
    assert db.get(low).state == JobState.KEPT and s.counts["delivered"] == 3 and hook.call_count == 3
    settings.scoring.min_score = 80
    make_pipeline(db, [], settings=settings).run()
    assert db.get(mid).state == JobState.BELOW_THRESHOLD and db.get(low).state == JobState.BELOW_THRESHOLD
    assert db.get(liked).state == JobState.KEPT  # acted on: stays in the tracker
    settings.scoring.min_score = 0
    make_pipeline(db, [], settings=settings).run()
    assert {db.get(pk).state for pk in (low, mid, liked)} == {JobState.KEPT}


def test_new_counts_only_jobs_found_this_run(db):
    leftover = make_job(job_id="old", title="Left over")
    db.insert_scraped([leftover], {leftover.pk: "left over|fjord labs|oslo"})
    events = []
    src = FakeSource("linkedin", {"linkedin:UK": ok(make_job(job_id="new", title="Fresh"))})
    s = make_pipeline(db, [src], on_event=events.append).run()
    assert s.counts["new"] == 1
    assert final_events(events)["filter"].message == (
        "1 new · 0 duplicates · 0 excluded places · 1 waiting from earlier runs"
    )


def test_sample_headline_and_no_deadline_flag_on_kept_jobs():
    assert sample_settings().ui.headline == "Software engineer, early career · Europe and the UK"
    for pk, answer in sample_answers().items():
        if answer["score"] >= sample_settings().scoring.min_score:
            assert "Deadline passed" not in answer["flags"], pk


def test_sample_start_dates_count_from_today():
    postings = {p["id"]: p for p in json.loads(SAMPLE_DATA.joinpath("sample_jobs.json").read_text(encoding="utf-8"))}
    assert not [i for i, p in postings.items() if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.get("start_date") or "")]
    today = date(2031, 5, 20)  # whatever day it is, the sample's start dates move with it
    answers = sample_answers(today)
    assert answers["sample:eu-01"]["start_date"] == "2031-07-19"
    assert answers["sample:uk-04"]["start_date"] == "2031-09-16"
    assert sample_answers(date(2031, 6, 1))["sample:eu-01"]["start_date"] == "2031-07-31"


# --- closed jobs ---


class FakeClosedCheck:
    """Says which pks are closed; records what each call was asked about."""

    def __init__(self, closed=(), note=""):
        self.closed, self.note, self.calls = set(closed), note, []

    def __call__(self, rows, progress):
        from jobscout.closed import ClosedCheck

        self.calls.append([r.pk for r in rows])
        progress(len(rows), len(rows))
        found = {r.pk: "closed on LinkedIn" for r in rows if r.pk in self.closed}
        return ClosedCheck(closed=found, linkedin_jobs=len(rows), actor_runs=1, note=self.note)


def test_cleanup_archives_closed_jobs(db):
    closed, still_open = scored_row(db, make_job(job_id="1")), scored_row(db, make_job(job_id="2"))
    applied = scored_row(db, make_job(job_id="3"), status=Status.APPLIED)
    check, events = FakeClosedCheck({closed, applied}), []
    s = make_pipeline(db, [], closed_check=check, on_event=events.append).run()
    assert s.status == "done"
    assert db.get(closed).archived_reason == "closed on LinkedIn"
    assert db.get(still_open).archived_reason is None
    assert db.get(applied).archived_reason is None
    assert sorted(check.calls[0]) == sorted([closed, still_open])  # Applied jobs are never checked
    assert s.counts["archived"] == 1 and s.counts["closed"] == 1
    assert final_events(events)["cleanup"].message == "1 archived (1 closed)"
    assert s.cost_usd == pytest.approx(0.001 + 0.0002 * 2)


def test_save_checks_jobs_kept_this_run(db, respx_mock):
    route = respx_mock.post(HOOK_URL).respond(200)
    old = scored_row(db, make_job(job_id="1", title="Data Intern"))
    src = FakeSource("linkedin", {"linkedin:EEA": ok(make_job(job_id="2", title="Product Intern"), make_job(job_id="3", title="Growth Intern"))})
    check, events = FakeClosedCheck({"linkedin:2"}), []
    s = make_pipeline(
        db, [src], provider=FakeProvider(scores={"linkedin:2": 90, "linkedin:3": 90}), closed_check=check,
        webhook=WebhookOutput(HOOK_URL, httpx.Client(), sleep=no_sleep), on_event=events.append,
    ).run()  # fmt: skip
    assert check.calls == [[old], ["linkedin:2", "linkedin:3"]]  # the old job is not checked twice
    assert db.get("linkedin:2").archived_reason == "closed on LinkedIn"
    sent = sorted(json.loads(c.request.content)["id"] for c in route.calls)
    assert sent == [old, "linkedin:3"]  # the closed job is never sent
    assert s.counts["closed"] == 1 and s.counts["archived"] == 1
    assert final_events(events)["save"].message.startswith("2 kept · 2 sent · 0 failed · 1 closed")


def test_closed_check_failure_does_not_fail_the_run(db):
    pk = scored_row(db, make_job(job_id="1"))
    check, events = FakeClosedCheck(note=LIMIT_MESSAGE), []
    s = make_pipeline(db, [], closed_check=check, on_event=events.append).run()
    assert s.status == "done" and db.get(pk).archived_reason is None
    assert final_events(events)["cleanup"].message == f"0 archived · closed-job check: {LIMIT_MESSAGE}"


def test_closed_check_off_runs_nothing(db):
    scored_row(db, make_job(job_id="1"))
    settings = Settings()
    settings.cleanup.closed = False
    check = FakeClosedCheck({"linkedin:1"})
    make_pipeline(db, [], settings=settings, closed_check=check).run()
    assert check.calls == []


def test_cleanup_reports_progress_while_checking(db):
    scored_row(db, make_job(job_id="1"))
    events = []
    make_pipeline(db, [], closed_check=FakeClosedCheck(), on_event=events.append).run()
    running = [e.message for e in events if e.step == "cleanup" and e.status == "running"]
    assert "Checking 1 of 1 kept jobs" in running


# --- LinkedIn hiring posts ---

POST_TEXT = (
    "I'm hiring an Associate Product Manager for my team in Amsterdam. First product role welcome, and you will "
    "work with me on the roadmap of our payments app. Message me if this sounds like you."
)
GERMAN_POST = (
    "Wir suchen eine Produktmanagerin oder einen Produktmanager für unser Team. Du arbeitest mit Design und "
    "Entwicklung an der Roadmap und sprichst jede Woche mit den Menschen, die das Produkt nutzen. Die Stelle ist "
    "für dich, wenn du neugierig auf Nutzer bist und aus dem, was du lernst, klare Entscheidungen machst."
)
PHRASE = "founder's associate"


def make_post(job_id, author="mara-lindqvist", text=POST_TEXT, **kw):
    """A fictional hiring post as the source stores it: no title, company or place until the AI reads it."""
    return make_job(
        source=POST_SOURCE, job_id=job_id, title="", company="", location="",
        url=f"https://example.com/posts/{job_id}", description=text, keyword=PHRASE, area="English",
        recruiter="Mara Lindqvist", recruiter_title="Head of Product at Kestrel Payments",
        recruiter_url=f"https://example.com/in/{author}", **kw,
    )  # fmt: skip


def posts_found(*posts, language="en", set_aside=None, found=None):
    """One posts area that ran one search and returned these posts (plus `set_aside` dropped for free)."""
    dropped = sum((set_aside or {}).values())
    n = found if found is not None else len(posts) + dropped
    return AreaResult(
        list(posts), n, True, set_aside=dict(set_aside or {}),
        searches=[SearchYield(PHRASE, language, n, [p.pk for p in posts])],
    )  # fmt: skip


def posts_source(**areas):
    return FakeSource(POST_SOURCE, {f"{POST_SOURCE}:{lang}": result for lang, result in areas.items()})


def own_team(score=80, roles=("Associate Product Manager",), **kw):
    answer = {
        "hirer": "own_team", "roles": list(roles), "company": "Kestrel Payments", "location": "Amsterdam, Netherlands",
        "seniority": "junior", "score": score, "reason": "Hires for her own team.", "flags": [], "start_date": "",
        "deadline": "",
    }  # fmt: skip
    answer.update(kw)
    return answer


def other_hirer(hirer, reason="Recruits for a client.", score=0):
    return {"hirer": hirer, "roles": ["Analyst"], "company": "", "location": "", "seniority": "unknown",
            "score": score, "reason": reason, "flags": [], "start_date": "", "deadline": ""}  # fmt: skip


class PostsProvider:
    """Answers job prompts as FakeProvider does and post prompts from `readings` (by pk); records each prompt."""

    def __init__(self, readings=None, scores=None):
        self.readings = readings or {}
        self._jobs = FakeProvider(scores)
        self.prompts = []

    def complete(self, prompt):
        self.prompts.append(prompt)
        if "<posts>\n" not in prompt:
            return self._jobs.complete(prompt)
        posts = json.loads(prompt.split("<posts>\n", 1)[1].rsplit("\n</posts>", 1)[0])
        return json.dumps([{"id": p["id"], **self.readings[p["id"]]} for p in posts if p["id"] in self.readings])

    def post_prompts(self):
        return [p for p in self.prompts if "<posts>\n" in p]


def _in_any_view(db, pk):
    views = [s.value for s in Status] + ["archived", "below"]
    return any(row.pk == pk for view in views for row in db.jobs_view(view))


def test_posts_pass_the_filter_step(db):
    settings = Settings()
    settings.filters.languages = ["en"]
    first, second, german = make_post("1"), make_post("2", author="tomas-brandt"), make_post("3", text=GERMAN_POST)
    events = []
    make_pipeline(
        db, [posts_source(en=posts_found(first, second, german))], provider=PostsProvider(), settings=settings,
        on_event=events.append,
    ).run()  # fmt: skip
    # Empty title, company and place: no excluded place, no excluded title, and two posts are not duplicates.
    assert db.get(first.pk).state == JobState.SCRAPED and db.get(second.pk).state == JobState.SCRAPED
    assert db.get(german.pk).state == JobState.EXCLUDED
    filtered = final_events(events)["filter"].message
    assert filtered == "2 new · 0 duplicates · 0 excluded places · 1 in another language"


def test_jobs_and_posts_get_their_own_prompts(db):
    job, post = make_job(job_id="1", title="Product Analyst"), make_post("2")
    provider = PostsProvider({post.pk: own_team()}, scores={job.pk: 90})
    s = make_pipeline(db, [FakeSource("linkedin", {"linkedin:EEA": ok(job)}), posts_source(en=posts_found(post))],
                      provider=provider).run()  # fmt: skip
    assert len(provider.prompts) == 2
    jobs_prompt, posts_prompt = provider.prompts
    assert "<jobs>" in jobs_prompt and "<posts>" not in jobs_prompt
    assert "<posts>" in posts_prompt and "<jobs>" not in posts_prompt
    assert db.get(job.pk).score == 90 and db.get(post.pk).score == 80
    assert s.counts["scored"] == 2 and s.counts["kept"] == 2


def test_the_cap_on_jobs_per_run_counts_posts_too(db):
    settings = Settings()
    settings.scoring.max_jobs_per_run = 1
    job, post = make_job(job_id="1", title="Product Analyst"), make_post("2")
    provider, events = PostsProvider({post.pk: own_team()}), []
    make_pipeline(db, [FakeSource("linkedin", {"linkedin:EEA": ok(job)}), posts_source(en=posts_found(post))],
                  provider=provider, settings=settings, on_event=events.append).run()  # fmt: skip
    assert provider.post_prompts() == [] and len(provider.prompts) == 1
    assert db.get(post.pk).state == JobState.SCRAPED
    assert final_events(events)["score"].message == "1 of 1 scored · 1 will be retried next run"


def test_own_team_post_becomes_a_lead(db):
    good, weak = make_post("1"), make_post("2", author="tomas-brandt")
    provider = PostsProvider({good.pk: own_team(80), weak.pk: own_team(40, roles=[], seniority="unknown")})
    s = make_pipeline(db, [posts_source(en=posts_found(good, weak))], provider=provider).run()
    lead = db.get(good.pk)
    assert (lead.title, lead.company, lead.location) == ("Associate Product Manager", "Kestrel Payments",
                                                         "Amsterdam, Netherlands")  # fmt: skip
    assert lead.employment_type == "Junior" and lead.score == 80 and lead.reason == "Hires for her own team."
    assert lead.state == JobState.KEPT and lead.dedup_key == "post|mara-lindqvist|associate product manager"
    low = db.get(weak.pk)
    assert low.title == "Role not named" and low.state == JobState.BELOW_THRESHOLD
    assert s.counts["scored"] == 2 and s.counts["kept"] == 1 and s.counts["below"] == 1
    assert s.counts["posts_not_own_team"] == 0


def test_other_hirers_are_set_aside_and_never_read_again(db):
    agency, news = make_post("1"), make_post("2", author="tomas-brandt")
    readings = {agency.pk: other_hirer("agency", score=75), news.pk: other_hirer("not_hiring", reason="")}
    found = posts_source(en=posts_found(agency, news))
    s = make_pipeline(db, [found], provider=PostsProvider(readings)).run()
    assert db.get(agency.pk).state == JobState.EXCLUDED  # a score on another hirer's post is ignored
    assert db.get(agency.pk).reason == "Recruits for a client."
    assert db.get(news.pk).state == JobState.EXCLUDED and db.get(news.pk).reason == "Not from the hiring team"
    assert not _in_any_view(db, agency.pk) and not _in_any_view(db, news.pk)
    assert s.counts["posts_not_own_team"] == 2 and s.counts["kept"] == 0 and s.counts["below"] == 0
    again = PostsProvider(readings)
    s2 = make_pipeline(db, [posts_source(en=posts_found(agency, news))], provider=again).run()
    assert again.post_prompts() == [] and s2.counts["posts_not_own_team"] == 0
    assert s2.counts["billed_linkedin_posts"] == 2  # bought again, read never again


def test_lead_in_an_excluded_place_is_excluded(db):
    settings = Settings()
    settings.filters.excluded_countries = ["Switzerland"]
    post = make_post("1")
    provider = PostsProvider({post.pk: own_team(90, location="Zurich, Switzerland")})
    s = make_pipeline(db, [posts_source(en=posts_found(post))], provider=provider, settings=settings).run()
    row = db.get(post.pk)
    assert row.state == JobState.EXCLUDED and row.reason == "Excluded place"
    assert s.counts["excluded"] == 1 and s.counts["kept"] == 0 and not _in_any_view(db, post.pk)


def test_invalid_hirer_retried_once_then_waits(db):
    post = make_post("1")
    provider = PostsProvider({post.pk: own_team(hirer="maybe")})
    s = make_pipeline(db, [posts_source(en=posts_found(post))], provider=provider).run()
    assert len(provider.post_prompts()) == 2  # asked again once
    assert db.get(post.pk).state == JobState.SCRAPED
    assert s.counts["failed_scoring"] == 1 and s.counts["scored"] == 0


def test_lead_and_job_with_same_title_both_stay(db):
    job = make_job(job_id="1", title="Associate Product Manager", company="Kestrel Payments",
                   location="Amsterdam, Netherlands")  # fmt: skip
    post = make_post("2")
    provider = PostsProvider({post.pk: own_team(90)}, scores={job.pk: 90})
    s = make_pipeline(db, [FakeSource("linkedin", {"linkedin:EEA": ok(job)}), posts_source(en=posts_found(post))],
                      provider=provider).run()  # fmt: skip
    assert db.get(job.pk).state == JobState.KEPT and db.get(post.pk).state == JobState.KEPT
    assert s.counts["duplicates"] == 0


def test_two_posts_by_one_author_same_roles_become_one(db):
    first, second = make_post("1"), make_post("2")
    provider = PostsProvider({first.pk: own_team(85), second.pk: own_team(80)})
    s = make_pipeline(db, [posts_source(en=posts_found(first, second))], provider=provider).run()
    assert {db.get(first.pk).state, db.get(second.pk).state} == {JobState.KEPT, JobState.DUPLICATE}
    assert s.counts["duplicates"] == 1


def test_limit_error_stops_posts_with_other_apify_sources(db):
    limit = ApifyError(LIMIT_MESSAGE, kind="limit")
    linkedin = FakeSource("linkedin", {"linkedin:EEA": AreaResult([], 0, False, limit)})
    posts = posts_source(en=posts_found(make_post("1")))
    events = []
    make_pipeline(db, [linkedin, posts], provider=PostsProvider(), on_event=events.append).run()
    assert posts.calls == []
    assert "posts" not in final_events(events)["score"].data  # the source never ran


def test_build_pipeline_wires_posts(db):
    s = Settings()
    s.linkedin.enabled = False
    s.scoring.provider = "ollama"
    s.linkedin_posts.enabled = True
    s.linkedin_posts.queries = [PHRASE]
    s.filters.languages = ["it", "de", "en"]
    with pytest.raises(ConfigError, match=r"^Add your Apify token first\.$"):
        build_pipeline(s, Secrets(), db, "p")
    with build_pipeline(s, Secrets(apify_token="t"), db, "p") as p:
        (source,) = p._sources
        assert isinstance(source, LinkedInPostsSource)
        assert source._languages == languages_for(s.filters.languages) == ["en", "it"]
    s.filters.languages = ["de"]  # neither English nor Italian: nothing to search
    with build_pipeline(s, Secrets(), db, "p") as p:
        assert p._sources == []
    s.filters.languages = ["en"]
    with build_pipeline(s, Secrets(), db, "p", for_rescore=True) as p:  # a re-score never searches
        assert p._sources == []


def test_posts_come_after_the_other_apify_sources(db):
    s = Settings()
    s.scoring.provider = "ollama"
    s.linkedin.keywords, s.linkedin.regions = ["product analyst"], ["EEA"]
    s.linkedin_posts.enabled = True
    s.linkedin_posts.queries = [PHRASE]
    s.wttj.enabled = True
    s.wttj.queries = ["AI engineer"]
    s.careers.enabled = True
    s.careers.pages = ["https://jobs.ashbyhq.com/example-labs"]
    with build_pipeline(s, Secrets(apify_token="t"), db, "p") as p:
        names = [src.name for src in p._sources]
    assert names.index("wttj") < names.index(POST_SOURCE) < names.index("careers")


def test_same_post_from_two_searches(db):
    post = make_post("1")
    events = []
    s = make_pipeline(
        db, [posts_source(en=posts_found(post), it=posts_found(post, language="it"))],
        provider=PostsProvider({post.pk: own_team(85)}), on_event=events.append, now=lambda: T1,
    ).run()  # fmt: skip
    assert [r.pk for r in db.jobs_view("to_review")] == [post.pk]  # stored once
    assert s.counts["billed_linkedin_posts"] == 2 and s.cost_usd == pytest.approx(2 * 0.0007)
    posts = final_events(events)["score"].data["posts"]
    assert posts["found"] == 2 and posts["seen_before"] == 0 and posts["scored"] == 1
    yields = [(y["language"], y["from_team"], y["at_or_above"]) for y in posts["searches"]]
    assert yields == [("en", 1, 1), ("it", 1, 1)]


def test_score_step_data_and_message(db):
    lead, agency = make_post("1"), make_post("2", author="tomas-brandt")
    readings = {lead.pk: own_team(85), agency.pk: other_hirer("agency")}
    found = posts_found(lead, agency, set_aside={"recruiters": 2, "company pages": 1})
    events = []
    s = make_pipeline(db, [posts_source(en=found)], provider=PostsProvider(readings), on_event=events.append).run()
    score = final_events(events)["score"]
    assert score.message == "2 of 2 scored · 1 post not from the hiring team"
    assert score.data["posts"] == {
        "found": 5,
        "set_aside": {"recruiters": 2, "company pages": 1},
        "seen_before": 0,
        "not_own_team": {"in_house": 0, "agency": 1, "aggregator": 0, "not_hiring": 0},
        "scored": 1,
        "searches": [
            {"phrase": PHRASE, "language": "en", "found": 5, "passed": 2, "from_team": 1, "at_or_above": 1,
             "waiting": 0, "min_score": 70},
        ],
    }  # fmt: skip
    assert funnel_line(score.data["posts"]) == (
        "LinkedIn posts: 5 found, 1 company page, 2 recruiters, 1 not from the hiring team, 1 scored"
    )
    assert s.counts["posts_set_aside"] == 3 and s.counts["posts_not_own_team"] == 1
    assert set(s.counts) == set(COUNT_KEYS)
    assert {"billed_linkedin_posts", "posts_set_aside", "posts_not_own_team", "emails_looked_up",
            "emails_found"} <= set(COUNT_KEYS)  # fmt: skip

    # A later run buys both posts again: they are seen before and read never again.
    events.clear()
    make_pipeline(db, [posts_source(en=posts_found(lead, agency))], provider=PostsProvider(readings),
                  on_event=events.append).run()  # fmt: skip
    again = final_events(events)["score"]
    assert again.message == "0 of 0 scored"
    assert again.data["posts"]["seen_before"] == 2 and again.data["posts"]["scored"] == 0
    assert again.data["posts"]["searches"][0]["from_team"] == 1  # counted with the state it already has

    # A run without the posts source has no posts in its Score step.
    events.clear()
    make_pipeline(db, [], on_event=events.append).run()
    assert "posts" not in final_events(events)["score"].data


def test_a_post_not_read_yet_shows_as_waiting(db):
    settings = Settings()
    settings.scoring.max_jobs_per_run = 1
    first, second = make_post("1"), make_post("2", author="tomas-brandt")
    events = []
    make_pipeline(db, [posts_source(en=posts_found(first, second))], provider=PostsProvider({first.pk: own_team()}),
                  settings=settings, on_event=events.append).run()  # fmt: skip
    (entry,) = final_events(events)["score"].data["posts"]["searches"]
    assert (entry["from_team"], entry["waiting"]) == (1, 1)


def test_rescore_uses_the_post_prompt(db, respx_mock):
    dropped, kept = make_post("1"), make_post("2", author="tomas-brandt")
    for post, page in ((dropped, "page-1"), (kept, "page-2")):
        db.insert_scraped([post], {post.pk: "||"})
        reading = PostReading(post.pk, "own_team", ["Analyst"], "Kestrel Payments", "Amsterdam", "junior", 85,
                              "Fits.", [], "", "")  # fmt: skip
        db.save_post_reading(reading, "Analyst", 70, f"post|{page}|analyst")
        db.mark_delivery(post.pk, "notion", "delivered", external_id=page, pushed_status=Status.TO_REVIEW)
        db.mark_delivery(post.pk, "webhook", "delivered", pushed_status=Status.TO_REVIEW)
    respx_mock.post(f"{NOTION_API}/databases/{DB_ID}/query").respond(
        200, json={"results": [_notion_page("page-1", "To review"), _notion_page("page-2", "To review")],
                   "has_more": False},
    )  # fmt: skip
    archive = respx_mock.patch(f"{NOTION_API}/pages/page-1").respond(200, json={"id": "page-1"})
    update = respx_mock.patch(f"{NOTION_API}/pages/page-2").respond(200, json={"id": "page-2"})
    hook = respx_mock.post(HOOK_URL).respond(200)
    settings = _notion_settings()
    settings.scoring.send_below_threshold = True  # a post set aside leaves the outputs all the same
    provider = PostsProvider({dropped.pk: other_hirer("not_hiring", reason="Shares a conference talk."),
                              kept.pk: own_team(95, roles=["Product Analyst"])})  # fmt: skip
    events = []
    apify = FakeApify()
    s = make_pipeline(
        db, [], provider=provider, settings=settings, on_event=events.append, apify=apify,
        notion=NotionClient("tok", httpx.Client(), sleep=no_sleep),
        webhook=WebhookOutput(HOOK_URL, httpx.Client(), sleep=no_sleep),
    ).rescore()  # fmt: skip

    assert s.status == "done"
    assert len(provider.prompts) == 1 and "<posts>" in provider.prompts[0] and "<jobs>" not in provider.prompts[0]
    gone = db.get(dropped.pk)
    assert gone.state == JobState.EXCLUDED and gone.reason == "Shares a conference talk."
    assert not _in_any_view(db, dropped.pk)
    assert json.loads(archive.calls[0].request.content) == {"archived": True}
    assert db.get_delivery(dropped.pk, "notion")["external_id"] is None
    assert db.get(kept.pk).title == "Product Analyst" and db.get(kept.pk).score == 95
    assert update.call_count == 1  # re-sent as a re-scored job is
    assert hook.call_count == 1 and json.loads(hook.calls[0].request.content)["id"] == kept.pk
    assert s.counts["posts_not_own_team"] == 1
    assert db.get(kept.pk).recruiter_url and not db.get(kept.pk).email_checked  # a lead that needs an email...
    assert apify.runs == []  # ...is never looked up by a re-score
    assert s.counts["emails_looked_up"] == 0 and s.counts["emails_found"] == 0
    score = final_events(events)["score"]
    assert score.message.startswith("2 of 2 scored · 1 post not from the hiring team")
    assert "posts" not in score.data  # a re-score searches nothing


# --- email lookup ---


class FakeApify:
    """Stands in for ApifyClient: records every run and answers with `answer` (items, or an error to raise)."""

    def __init__(self, answer=()):
        self.answer = answer
        self.runs = []

    def run_actor(self, actor, payload):
        self.runs.append((actor, payload))
        if isinstance(self.answer, Exception):
            raise self.answer
        return list(self.answer)


def found(*authors):
    """The email actor's items: each author has a work email at kestrel.example."""
    return [{"linkedinUrl": f"https://example.com/in/{a}", "email": f"{a.split('-')[0]}@kestrel.example"}
            for a in authors]  # fmt: skip


def stored_lead(db, job_id, author, score=85, profile=True, url=None):
    """A post the AI already read as a lead from the hiring team (kept at 70 or more)."""
    post = make_post(job_id, author=author)
    if not profile:
        post = replace(post, recruiter_url="")
    if url is not None:
        post = replace(post, recruiter_url=url)
    db.insert_scraped([post], {post.pk: f"post|{author}|{job_id}"})
    reading = PostReading(post.pk, "own_team", ["Analyst"], "Kestrel Payments", "Amsterdam", "junior", score,
                          "Fits.", [], "", "")  # fmt: skip
    db.save_post_reading(reading, f"Analyst {job_id}", 70, f"post|{author}|analyst-{job_id}")
    return post.pk


def email_settings(cap=10):
    settings = Settings()
    settings.linkedin_posts.max_email_lookups_per_run = cap
    return settings


def test_emails_only_for_kept_leads_best_first_capped(db):
    good = stored_lead(db, "1", "mara-lindqvist", score=80)
    best = stored_lead(db, "2", "tomas-varga", score=95)
    stored_lead(db, "3", "ines-moreau", score=50)  # below the minimum
    stored_lead(db, "4", "oskar-lund", score=99, profile=False)  # no profile link
    scored_row(db, make_job(job_id="5", recruiter_url="https://example.com/in/sunniva-dahl"))  # a job, not a lead
    apify, events = FakeApify(found("tomas-varga", "mara-lindqvist")), []
    s = make_pipeline(db, [], settings=email_settings(cap=1), apify=apify, on_event=events.append).run()
    assert apify.runs == [(EMAIL_ACTOR, {"profileScraperMode": EMAIL_MODE,
                                         "urls": ["https://example.com/in/tomas-varga"]})]  # fmt: skip
    assert db.get(best).recruiter_email == "tomas@kestrel.example" and db.get(best).email_checked
    assert not db.get(good).email_checked  # waits for the next run
    assert s.counts["emails_looked_up"] == 1 and s.counts["emails_found"] == 1
    assert final_events(events)["save"].message == "0 kept · 0 sent · 0 failed · 1 email found"

    s = make_pipeline(db, [], settings=email_settings(cap=1), apify=apify).run()
    assert apify.runs[-1][1]["urls"] == ["https://example.com/in/mara-lindqvist"]
    assert db.get(good).recruiter_email == "mara@kestrel.example"
    # Every lead is looked up once: a third run sends nothing.
    make_pipeline(db, [], settings=email_settings(cap=1), apify=apify).run()
    assert len(apify.runs) == 2


def test_cap_zero_makes_no_call(db):
    pk = stored_lead(db, "1", "mara-lindqvist")
    apify, events = FakeApify(found("mara-lindqvist")), []
    s = make_pipeline(db, [], settings=email_settings(cap=0), apify=apify, on_event=events.append).run()
    assert apify.runs == [] and not db.get(pk).email_checked
    assert "email" not in final_events(events)["save"].message
    assert s.counts["emails_looked_up"] == 0 and s.cost_usd == 0


def test_no_candidates_makes_no_call(db):
    apify, events = FakeApify(), []
    make_pipeline(db, [], settings=email_settings(), apify=apify, on_event=events.append).run()
    assert apify.runs == []
    assert final_events(events)["save"].message == "0 kept · 0 sent · 0 failed"


def test_email_lookup_error_fails_nothing(db, respx_mock):
    route = respx_mock.post(HOOK_URL).respond(200)
    pk = stored_lead(db, "1", "mara-lindqvist")
    apify, events = FakeApify(ApifyError(LIMIT_MESSAGE, kind="limit")), []
    s = make_pipeline(
        db, [], settings=email_settings(), apify=apify, on_event=events.append,
        webhook=WebhookOutput(HOOK_URL, httpx.Client(), sleep=no_sleep),
    ).run()  # fmt: skip
    assert s.status == "done" and route.call_count == 1  # the lead is still sent, without an email
    message = final_events(events)["save"].message
    assert message == "0 kept · 1 sent · 0 failed · email lookup: Apify monthly limit reached"  # its own words
    assert not db.get(pk).email_checked  # tried again next run
    assert s.counts["emails_looked_up"] == 0 and s.cost_usd == 0


NO_ANSWER = " · email lookup: no usable answer from the actor; tried again next run"


@pytest.mark.parametrize(
    "answer",
    [
        [],  # no item at all
        [{"linkedinUrl": "https://example.com/in/oskar-lund", "email": "oskar@birchway.example"}, None],  # none sent
    ],
)
def test_email_lookup_with_no_usable_answer_marks_nothing(db, answer):
    mara, tomas = stored_lead(db, "1", "mara-lindqvist"), stored_lead(db, "2", "tomas-varga")
    apify, events = FakeApify(answer), []
    s = make_pipeline(db, [], settings=email_settings(), apify=apify, on_event=events.append).run()
    assert len(apify.runs) == 1
    assert not db.get(mara).email_checked and not db.get(tomas).email_checked  # tried again next run
    assert s.counts["emails_looked_up"] == 0 and s.counts["emails_found"] == 0
    assert s.cost_usd == pytest.approx(2 * 0.01)  # the run was billed all the same
    assert final_events(events)["save"].message == "0 kept · 0 sent · 0 failed" + NO_ANSWER
    make_pipeline(db, [], settings=email_settings(), apify=FakeApify(found("mara-lindqvist"))).run()
    assert db.get(mara).recruiter_email == "mara@kestrel.example" and db.get(tomas).email_checked


def test_email_of_a_profile_looked_up_before_is_copied_not_paid_again(db):
    first = stored_lead(db, "1", "mara-lindqvist")
    nobody = stored_lead(db, "2", "tomas-varga")
    make_pipeline(db, [], settings=email_settings(), apify=FakeApify(found("mara-lindqvist"))).run()
    assert db.get(first).recruiter_email == "mara@kestrel.example" and db.get(nobody).email_checked

    again = stored_lead(db, "3", "mara-lindqvist")  # a later lead by an author already looked up
    again_nobody = stored_lead(db, "4", "tomas-varga")
    new = stored_lead(db, "5", "ines-moreau")
    apify, events = FakeApify(found("ines-moreau")), []
    s = make_pipeline(db, [], settings=email_settings(), apify=apify, on_event=events.append).run()
    assert apify.runs[0][1]["urls"] == ["https://example.com/in/ines-moreau"]
    assert db.get(again).recruiter_email == "mara@kestrel.example" and db.get(again).email_checked
    assert db.get(again_nobody).recruiter_email == "" and db.get(again_nobody).email_checked
    assert db.get(new).recruiter_email == "ines@kestrel.example"
    assert s.cost_usd == pytest.approx(0.01)  # only the new profile is paid for
    assert s.counts["emails_looked_up"] == 1 and s.counts["emails_found"] == 2
    assert final_events(events)["save"].message == "0 kept · 0 sent · 0 failed · 2 emails found"

    apify = FakeApify(found("mara-lindqvist"))
    stored_lead(db, "6", "mara-lindqvist")
    make_pipeline(db, [], settings=email_settings(), apify=apify).run()
    assert apify.runs == []  # nothing left to look up: no actor run at all


def test_lead_without_a_profile_slug_is_never_sent(db):
    company = stored_lead(db, "1", "kestrel", url="https://example.com/company/kestrel-payments")
    mara = stored_lead(db, "2", "mara-lindqvist")
    apify = FakeApify(found("mara-lindqvist"))
    s = make_pipeline(db, [], settings=email_settings(), apify=apify).run()
    assert apify.runs[0][1]["urls"] == ["https://example.com/in/mara-lindqvist"]
    assert db.get(company).email_checked and db.get(company).recruiter_email == ""
    assert db.get(mara).recruiter_email == "mara@kestrel.example"
    assert s.cost_usd == pytest.approx(0.01)

    apify = FakeApify(found("mara-lindqvist"))
    stored_lead(db, "3", "kestrel", url="https://example.com/company/kestrel-payments")
    make_pipeline(db, [], settings=email_settings(), apify=apify).run()
    assert apify.runs == []


def test_email_before_first_webhook_send(db, respx_mock):
    pk = stored_lead(db, "1", "mara-lindqvist")
    seen = []

    def send(request):
        seen.append(db.get(json.loads(request.content)["id"]).recruiter_email)
        return httpx.Response(200)

    hook = respx_mock.post(HOOK_URL).mock(side_effect=send)
    make_pipeline(
        db, [], settings=email_settings(), apify=FakeApify(found("mara-lindqvist")),
        webhook=WebhookOutput(HOOK_URL, httpx.Client(), sleep=no_sleep),
    ).run()  # fmt: skip
    assert seen == ["mara@kestrel.example"]
    assert db.get_delivery(pk, "webhook")["state"] == "delivered"
    assert json.loads(hook.calls[0].request.content)["recruiter_email"] == "mara@kestrel.example"


def test_late_email_requeues_outputs(db, respx_mock):
    late, none = stored_lead(db, "1", "mara-lindqvist"), stored_lead(db, "2", "tomas-varga")
    for pk, page in ((late, "page-1"), (none, "page-2")):
        db.mark_delivery(pk, "notion", "delivered", external_id=page, pushed_status=Status.TO_REVIEW)
        db.mark_delivery(pk, "webhook", "delivered", pushed_status=Status.TO_REVIEW)
    respx_mock.post(f"{NOTION_API}/databases/{DB_ID}/query").respond(
        200, json={"results": [_notion_page("page-1", "To review"), _notion_page("page-2", "To review")],
                   "has_more": False},
    )  # fmt: skip
    update = respx_mock.patch(f"{NOTION_API}/pages/page-1").respond(200, json={"id": "page-1"})
    untouched = respx_mock.patch(f"{NOTION_API}/pages/page-2").respond(200, json={"id": "page-2"})
    respx_mock.patch(f"{NOTION_API}/databases/{DB_ID}").respond(200, json={})
    hook = respx_mock.post(HOOK_URL).respond(200)
    s = make_pipeline(
        db, [], settings=_notion_settings(), apify=FakeApify(found("mara-lindqvist")),
        notion=NotionClient("tok", httpx.Client(), sleep=no_sleep),
        webhook=WebhookOutput(HOOK_URL, httpx.Client(), sleep=no_sleep),
    ).run()  # fmt: skip
    assert s.counts["emails_looked_up"] == 2 and s.counts["emails_found"] == 1
    assert [json.loads(c.request.content)["id"] for c in hook.calls] == [late]  # sent again, with its email
    assert update.call_count == 1 and untouched.call_count == 0
    d = db.get_delivery(late, "notion")
    assert (d["state"], d["external_id"]) == ("delivered", "page-1")  # the same page, updated
    assert json.loads(update.calls[0].request.content)["properties"]["Recruiter Email"] == {
        "email": "mara@kestrel.example"
    }


def notion_email_leads(db, respx_mock, *, with_email=("mara-lindqvist", "tomas-varga"), without=()):
    """Kept leads for Notion: those in `with_email` already have a work email. Returns (pks, calls, pages route)."""
    pks = []
    for i, author in enumerate((*with_email, *without), 1):
        pk = stored_lead(db, str(i), author)
        if author in with_email:
            db.set_email_checked(pk, f"{author.split('-')[0]}@kestrel.example")
        pks.append(pk)
    calls = []

    def page(request):
        calls.append("page")
        return httpx.Response(200, json={"id": f"page-{len(calls)}"})

    def database(request):
        calls.append("database")
        return httpx.Response(200, json={})

    respx_mock.post(f"{NOTION_API}/databases/{DB_ID}/query").respond(200, json={"results": [], "has_more": False})
    respx_mock.post(f"{NOTION_API}/pages").mock(side_effect=page)
    ensure = respx_mock.patch(f"{NOTION_API}/databases/{DB_ID}").mock(side_effect=database)
    return pks, calls, ensure


def run_with_notion(db, **kw):
    return make_pipeline(
        db, [], settings=_notion_settings(), notion=NotionClient("tok", httpx.Client(), sleep=no_sleep), **kw
    ).run()


def test_notion_email_property_ensured_once_before_the_first_send(db, respx_mock):
    pks, calls, ensure = notion_email_leads(db, respx_mock)
    s = run_with_notion(db)
    assert ensure.call_count == 1
    assert calls == ["database", "page", "page"]
    assert all(db.get_delivery(pk, "notion")["state"] == "delivered" for pk in pks)
    assert s.counts["delivered"] == 2 and s.counts["delivery_failed"] == 0


def test_notion_email_property_not_ensured_when_no_row_has_an_email(db, respx_mock):
    pks, calls, ensure = notion_email_leads(db, respx_mock, with_email=(), without=("mara-lindqvist",))
    run_with_notion(db)
    assert ensure.call_count == 0 and calls == ["page"]


def test_notion_email_property_not_ensured_when_notion_is_off(db, respx_mock):
    notion_email_leads(db, respx_mock)
    hook = respx_mock.post(HOOK_URL).respond(200)
    make_pipeline(db, [], webhook=WebhookOutput(HOOK_URL, httpx.Client(), sleep=no_sleep)).run()
    assert hook.call_count == 2
    assert not any(c.request.url.path.startswith("/v1/databases") for c in respx_mock.calls)


def test_failed_email_property_leaves_emails_out_and_fails_no_delivery(db, respx_mock):
    pks, calls, ensure = notion_email_leads(db, respx_mock)
    ensure.mock(return_value=httpx.Response(403, json={}))
    events = []
    s = run_with_notion(db, on_event=events.append)
    assert ensure.call_count == 1
    pages = [c for c in respx_mock.calls if c.request.url.path == "/v1/pages"]
    assert len(pages) == 2
    assert all("Recruiter Email" not in json.loads(c.request.content)["properties"] for c in pages)
    assert all(db.get_delivery(pk, "notion")["state"] == "delivered" for pk in pks)
    assert s.counts["delivered"] == 2 and s.counts["delivery_failed"] == 0
    assert final_events(events)["save"].message.endswith(" · emails left out of Notion this run")
    assert all(db.get(pk).recruiter_email for pk in pks)  # still stored, and in the CSV and the webhook


def test_status_changed_before_save_is_skipped(db):
    lead, no_link = make_post("1"), replace(make_post("2", author="tomas-varga"), recruiter_url="")
    readings = {lead.pk: own_team(90), no_link.pk: own_team(95, roles=["Product Analyst"])}
    apify = FakeApify(found("mara-lindqvist"))

    def mark_not_interested(event):
        if event.step == "score" and event.status != "running":  # after scoring, before Save
            db.set_status(lead.pk, Status.NOT_INTERESTED)

    s = make_pipeline(
        db, [posts_source(en=posts_found(lead, no_link))], provider=PostsProvider(readings),
        settings=email_settings(), apify=apify, on_event=mark_not_interested,
    ).run()  # fmt: skip
    assert db.get(lead.pk).state == JobState.KEPT and db.get(no_link.pk).state == JobState.KEPT
    assert apify.runs == []  # neither is sent to the email actor
    assert s.counts["emails_looked_up"] == 0


def test_email_cost_in_run_cost(db):
    stored_lead(db, "1", "mara-lindqvist")
    stored_lead(db, "2", "tomas-varga")
    s = make_pipeline(db, [], settings=email_settings(), apify=FakeApify(found("mara-lindqvist"))).run()
    assert s.counts["emails_looked_up"] == 2 and s.counts["emails_found"] == 1
    assert s.cost_usd == pytest.approx(2 * 0.01)  # each profile sent is paid for, found or not


def test_sample_and_rescore_never_look_up(db):
    settings = sample_settings()
    settings.linkedin_posts.enabled = True
    settings.linkedin_posts.queries = [PHRASE]
    with build_pipeline(settings, Secrets(apify_token="t"), db, SAMPLE_PROFILE, sample=True) as p:
        assert p._apify is None
        s = p.run()
    assert s.status == "done" and s.counts["emails_looked_up"] == 0

    pk = stored_lead(db, "1", "mara-lindqvist")
    apify = FakeApify(found("mara-lindqvist"))
    s = make_pipeline(db, [], provider=PostsProvider(), settings=email_settings(), apify=apify).rescore()
    assert apify.runs == [] and not db.get(pk).email_checked and s.counts["emails_looked_up"] == 0


def test_build_pipeline_wires_the_email_lookup(db):
    s = Settings()
    s.scoring.provider = "ollama"
    s.linkedin.enabled = False
    s.linkedin_posts.enabled = True
    s.linkedin_posts.queries = [PHRASE]
    with build_pipeline(s, Secrets(apify_token="t"), db, "p") as p:
        assert p._apify is not None
    with build_pipeline(s, Secrets(apify_token="t"), db, "p", for_rescore=True) as p:
        assert p._apify is None
    s.linkedin_posts.max_email_lookups_per_run = 0
    with build_pipeline(s, Secrets(apify_token="t"), db, "p") as p:
        assert p._apify is None
    s.linkedin_posts.max_email_lookups_per_run = 10
    s.linkedin_posts.enabled = False
    with build_pipeline(s, Secrets(apify_token="t"), db, "p") as p:
        assert p._apify is None


def test_build_pipeline_no_email_lookup_when_the_source_searches_nothing(db):
    """On but with nothing to search, the source costs $0.00 in the estimate: no email lookup is paid either."""
    s = Settings()
    s.scoring.provider = "ollama"
    s.linkedin.enabled = False
    s.linkedin_posts.enabled = True
    s.linkedin_posts.queries = []
    s.startup_queries = []
    with build_pipeline(s, Secrets(apify_token="t"), db, "p") as p:
        assert p._apify is None
    s.linkedin_posts.queries = [PHRASE]
    s.filters.languages = ["de"]  # no language the source can search in
    with build_pipeline(s, Secrets(apify_token="t"), db, "p") as p:
        assert p._apify is None


def test_late_rescore_cannot_hide_jobs_or_posts_acted_on_during_ai_call(db):
    job, post = make_job(), make_post("late")
    for item in (job, post):
        scored_row(db, item)
        db.mark_delivery(item.pk, "webhook", "delivered", pushed_status=Status.TO_REVIEW)

    class DuringCall(PostsProvider):
        def complete(self, prompt):
            pk = post.pk if "<posts>" in prompt else job.pk
            db.set_status(pk, Status.APPLIED)
            return super().complete(prompt)

    provider = DuringCall({post.pk: other_hirer("agency")}, {job.pk: 5})
    summary = make_pipeline(db, [], provider).rescore()
    assert summary.status == "done" and summary.counts["scored"] == 0
    assert {r.pk for r in db.jobs_view("applied")} == {job.pk, post.pk}
    for item in (job, post):
        assert db.get(item.pk).score == 80
        assert db.get_delivery(item.pk, "webhook")["state"] == "delivered"


def test_unexpected_error_text_is_not_persisted_in_run_or_events(db, monkeypatch):
    def broken():
        raise RuntimeError("private request body")

    pipeline = sample_pipeline(db)
    monkeypatch.setattr(pipeline, "_filter", broken)
    summary = pipeline.run()
    assert summary.status == "error" and summary.error == "The run stopped unexpectedly."
    assert "private request body" not in repr(db.events(summary.run_id))


def test_wellfound_cost_counts_completed_searches_even_without_results(db):
    from jobscout.sources.wellfound import WellfoundSource

    class Actor:
        def run_actor(self, actor, payload):
            if payload["query"] == "second":
                raise ApifyError("Limit reached", kind="limit")
            return []

    settings = Settings()
    settings.wellfound.queries = ["first", "second", "third"]
    board = WellfoundSource(settings.wellfound, Actor(), threading.Event())
    summary = make_pipeline(db, [board], settings=settings).run()
    assert summary.counts["billed_wellfound"] == 0
    assert summary.cost_usd == pytest.approx(0.005)

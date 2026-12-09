"""The run log of LinkedIn hiring posts: the post-only dedup key, the funnel line and each search's yield."""

from conftest import make_job

from jobscout._posts import funnel_line, post_dedup_key, profile_slug, search_yield, yield_line
from jobscout.models import POST_SOURCE, JobState, PostReading
from jobscout.normalize import dedup_key
from jobscout.sources import SearchYield


def test_post_dedup_key_uses_the_profile_slug_and_the_folded_title():
    key = post_dedup_key("https://example.com/in/Mara-Lindqvist?trk=feed", "  Associate  Product Manager ")
    assert key == "post|mara-lindqvist|associate product manager"
    assert key.split("|")[2] == dedup_key("  Associate  Product Manager ", "", "").split("|")[0]


def test_post_dedup_key_never_equals_a_jobs_key():
    assert post_dedup_key("https://example.com/in/mara", "Analyst") != dedup_key("Analyst", "", "")
    assert post_dedup_key("https://example.com/in/mara", "Analyst").startswith("post|")


def test_post_without_a_profile_link_gets_no_key():
    # Two authors without a link must never be merged because their posts name the same role.
    assert post_dedup_key("", "Role not named") == ""
    assert post_dedup_key("https://example.com/company/fjord-labs", "Analyst") == ""


def test_profile_slug():
    assert profile_slug("https://example.com/in/Tomas-Brandt/") == "tomas-brandt"
    assert profile_slug("https://example.com/in/tomas-brandt?miniProfileUrn=x#top") == "tomas-brandt"
    assert profile_slug("https://example.com/company/fjord-labs") == ""


def test_profile_slug_is_the_email_lookups_one():
    """One rule for both: a percent-encoded link gives the same slug (and the same dedup key) as the plain one."""
    from jobscout import emails

    assert profile_slug is emails.profile_slug
    assert profile_slug("https://example.com/in/in%C3%A9s-moreau") == "inés-moreau"
    assert post_dedup_key("https://example.com/in/in%C3%A9s-moreau", "Analyst") == post_dedup_key(
        "https://example.com/in/Inés-Moreau/", "Analyst"
    )


def _data(**kw):
    data = {
        "found": 25,
        "set_aside": {"recruiters": 8, "company pages": 6},
        "seen_before": 0,
        "not_own_team": {"in_house": 2, "agency": 3, "aggregator": 2, "not_hiring": 0},
        "scored": 4,
        "searches": [],
    }
    data.update(kw)
    return data


def test_funnel_line_matches_the_spec_example():
    assert funnel_line(_data()) == (
        "LinkedIn posts: 25 found, 6 company pages, 8 recruiters, 7 not from the hiring team, 4 scored"
    )


def test_funnel_line_orders_reasons_counts_seen_before_and_uses_singulars():
    data = _data(
        found=12,
        set_aside={"job lists": 1, "not about hiring": 2, "recruiters": 1, "company pages": 1},
        seen_before=5,
        not_own_team={"agency": 1},
        scored=0,
    )
    assert funnel_line(data) == (
        "LinkedIn posts: 12 found, 1 company page, 1 recruiter, 2 not about hiring, 1 job list, 5 seen before,"
        " 1 not from the hiring team, 0 scored"
    )


def test_funnel_line_leaves_out_zero_parts_but_always_says_scored():
    data = _data(found=0, set_aside={"recruiters": 0}, not_own_team={"agency": 0}, scored=0)
    assert funnel_line(data) == "LinkedIn posts: 0 found, 0 scored"


def _entry(**kw):
    entry = {
        "phrase": "founder's associate", "language": "en", "found": 12, "passed": 9, "from_team": 5,
        "at_or_above": 1, "waiting": 0, "min_score": 70,
    }  # fmt: skip
    entry.update(kw)
    return entry


def test_yield_line_matches_the_spec_example():
    assert yield_line(_entry()) == (
        "founder's associate, English: 12 found, 9 after free filters, 5 from the hiring team, 1 at or above 70"
    )


def test_yield_line_adds_waiting_and_names_italian():
    line = yield_line(_entry(language="it", waiting=2, min_score=60))
    assert line == (
        "founder's associate, Italian: 12 found, 9 after free filters, 5 from the hiring team, 1 at or above 60,"
        " 2 waiting"
    )


def test_yield_line_for_a_search_that_found_nothing():
    entry = _entry(found=0, passed=0, from_team=0, at_or_above=0)
    assert yield_line(entry) == "founder's associate, English: 0 found"


def _post(db, job_id):
    job = make_job(source=POST_SOURCE, job_id=job_id, title="", company="", location="", description="A post.")
    db.insert_scraped([job], {job.pk: "||"})
    return job.pk


def _read(db, pk, score):
    reading = PostReading(pk, "own_team", ["Analyst"], "Fjord Labs", "Oslo", "junior", score, "Fits.", [], "", "")
    db.save_post_reading(reading, "Analyst", 70, f"post|a|{pk}")


def test_search_yield_reads_each_passed_posts_current_row(db):
    kept, below, waiting, aside = (_post(db, str(n)) for n in range(1, 5))
    _read(db, kept, 85)
    _read(db, below, 40)
    db.set_aside(aside, "An agency.")
    searches = [
        SearchYield("founder's associate", "en", 7, [kept, below, waiting, aside]),
        SearchYield("founder's associate", "it", 2, [kept]),
        SearchYield("chief of staff", "en", 0, []),
    ]
    assert search_yield(db, searches, 70) == [
        {"phrase": "founder's associate", "language": "en", "found": 7, "passed": 4, "from_team": 2,
         "at_or_above": 1, "waiting": 1, "min_score": 70},
        {"phrase": "founder's associate", "language": "it", "found": 2, "passed": 1, "from_team": 1,
         "at_or_above": 1, "waiting": 0, "min_score": 70},
        {"phrase": "chief of staff", "language": "en", "found": 0, "passed": 0, "from_team": 0,
         "at_or_above": 0, "waiting": 0, "min_score": 70},
    ]  # fmt: skip
    assert db.get(kept).state == JobState.KEPT  # only read, never changed

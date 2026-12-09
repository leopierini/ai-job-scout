"""The LinkedIn hiring posts source: queries, period, parsing, the free filters and the search loop."""

import json
import threading
from pathlib import Path

from jobscout.errors import ApifyError
from jobscout.models import POST_SOURCE
from jobscout.settings import LinkedInPostsSettings
from jobscout.sources import AreaResult, SearchArea, SearchYield, linkedin_posts
from jobscout.sources.linkedin_posts import (
    LinkedInPostsSource,
    languages_for,
    parse_item,
    period,
    phrases,
    query,
    set_aside_reason,
)

ITEMS = json.loads((Path(__file__).parent / "fixtures" / "linkedin_posts_items.json").read_text(encoding="utf-8"))
HOUR, DAY = 3600, 86400
MARA, TOMAS, SUNNIVA, GIULIA = (
    "linkedin_posts:7138201945560178201",
    "linkedin_posts:7137884412067733504",
    "linkedin_posts:7136600000777788881",
    "linkedin_posts:7136500000333344445",
)
ODD = "linkedin_posts:7136400000222233334"  # the fixture's item with odd field types: still a Job


def post(**fields):
    """A post that passes every free filter, with some fields replaced."""
    base = {
        "postUrl": "https://example.com/posts/mara-lindqvist_hiring-activity-7138201945560178201-aBcD",
        "postUrn": "urn:li:activity:7138201945560178201",
        "text": "I'm hiring an Associate Product Manager to join my team at Kestrel Payments, remote in Europe.",
        "postedAt": "2026-12-07T09:14:00.000Z",
        "authorName": "Mara Lindqvist",
        "authorHeadline": "Head of Product at Kestrel Payments",
        "authorLinkedinUrl": "https://example.com/in/mara-lindqvist",
        "authorType": "person",
    }
    return base | fields


class FakeApify:
    """Stands in for ApifyClient: records every run and answers from a list of item lists, or raises."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.runs: list[tuple[str, dict]] = []

    def run_actor(self, actor, payload):
        self.runs.append((actor, payload))
        answer = self.answers[len(self.runs) - 1] if len(self.runs) <= len(self.answers) else self.answers[-1]
        if isinstance(answer, Exception):
            raise answer
        return answer


def make_source(apify, queries=("founder's associate", "product builder"), languages=("en",), **settings):
    cancel = threading.Event()
    source = LinkedInPostsSource(
        LinkedInPostsSettings(enabled=True, queries=list(queries), **settings), list(languages), apify, cancel
    )
    return source, cancel


def run_area(source, window=7 * DAY, language="en"):
    area = next(a for a in source.areas() if a.params["language"] == language)
    calls = []
    result = source.search_area(area, window, lambda *args: calls.append(args))
    return result, calls


# --- the query ---


def test_query_per_language():
    assert query("founder's associate", "en") == (
        '("I\'m hiring" OR "my team" OR "join my team") AND "founder\'s associate"'
    )
    assert query("product builder", "it") == (
        '("stiamo assumendo" OR "nel mio team" OR "cerchiamo") AND "product builder"'
    )


def test_query_strips_quotes_and_keeps_one_phrase():
    q = query('AI "builder" OR x', "en")
    assert q.endswith('AND "AI builder OR x"')
    assert q.count('"') == 8  # 3 template phrases + 1 role phrase, each a pair


def test_languages_for():
    assert languages_for([]) == ["en"]
    assert languages_for(["en"]) == ["en"]
    assert languages_for(["it"]) == ["it"]
    assert languages_for(["it", "en"]) == ["en", "it"]
    assert languages_for(["de"]) == []


def test_period():
    for seconds in (HOUR, 25 * HOUR, 30 * HOUR):
        assert period(seconds) == "PAST_24_HOURS"
    for seconds in (30 * HOUR + 1, 7 * DAY, 15 * DAY, 30 * DAY):
        assert period(seconds) == "PAST_WEEK"


# --- one item ---


def test_parse_item_fields():
    job = parse_item(post(), "associate product manager", "en")
    assert job.source == POST_SOURCE
    assert job.job_id == "7138201945560178201"
    assert job.pk == MARA
    assert job.url == post()["postUrl"]
    assert job.description == post()["text"]
    assert job.posted == "2026-12-07"
    assert job.keyword == "associate product manager"
    assert job.area == "English"
    assert (job.recruiter, job.recruiter_title, job.recruiter_url) == (
        "Mara Lindqvist",
        "Head of Product at Kestrel Payments",
        "https://example.com/in/mara-lindqvist",
    )
    assert (job.title, job.company, job.location, job.recruiter_email) == ("", "", "", "")
    assert parse_item(post(), "product builder", "it").area == "Italian"


def test_parse_item_id_falls_back_to_the_url_then_gives_up():
    assert parse_item(post(postUrn=None), "x", "en").job_id == "7138201945560178201"
    assert parse_item(post(postUrn="urn:li:activity:abc"), "x", "en").job_id == "7138201945560178201"
    assert parse_item(post(postUrn=None, postUrl="https://example.com/posts/nothing-here"), "x", "en") is None
    assert parse_item(post(postUrn={}, postUrl=5), "x", "en") is None


def test_parse_item_cuts_the_description():
    assert len(parse_item(post(text="a" * 9000), "x", "en").description) == 6000


# --- the free filters ---


def test_free_filters_drop_strong_signals():
    assert set_aside_reason(post(authorType="company")) == "company pages"
    for headline in (
        "Senior Talent Acquisition Partner",
        "Executive Search | Tech",
        "Head of People & Culture",
        "Selezione del personale",
    ):
        assert set_aside_reason(post(authorHeadline=headline)) == "recruiters", headline
    assert set_aside_reason(post(text="I'm hiring!")) == "not about hiring"
    ended = "My role at Example Corp ended last week, " + "and so on " * 10
    assert set_aside_reason(post(text=ended)) == "not about hiring"
    assert set_aside_reason(post(text="Happy news: I am open to work, " + "and so on " * 10)) == "not about hiring"
    links = " ".join(f"https://lnkd.in/ab{i}" for i in range(4))
    assert set_aside_reason(post(text=f"Open roles, join my team: {links}")) == "job lists"
    three = "Join my team: https://lnkd.in/a1 https://lnkd.in/b2 https://lnkd.in/c3 !!"
    assert set_aside_reason(post(text=three)) is None
    assert set_aside_reason(post()) is None


def test_own_news_rules_keep_hiring_posts_that_use_the_same_words():
    for text in (
        "In my role I've ended up owning too much, so I'm hiring for my team: a product associate.",
        "My role has ended up covering three products, which is why I'm hiring for my team.",
        "I'm hiring for my team and we are open to working with people at the start of their career.",
        "I'm hiring for my team. I'm open to work from anywhere in Europe for the right person.",
        "I'm hiring for my team, open to work from anywhere in Europe for the right person.",
        "Our client is open to work with juniors. I'm hiring for my team in Milan this autumn.",
    ):
        assert set_aside_reason(post(text=text)) is None, text
    for text in (
        "My role ended last week and I am looking for my next opportunity in product, " + "thanks " * 5,
        "My role with Example Corp has ended, so " + "thanks " * 10,
        "Update: I'm open to work in product roles across Europe, " + "thanks " * 5,
        "Big news: I am open to work after five great years, #OpenToWork " + "thanks " * 5,
        "I completed my internship at Example Corp last month, " + "thanks " * 5,
    ):
        assert set_aside_reason(post(text=text)) == "not about hiring", text


def test_own_news_rules_skip_posts_with_a_first_person_hiring_phrase():
    for text in (
        "Kestrel Payments needs a product associate to work with me on payments. #hiring #opentowork "
        "#productmanagement",
        "I completed my internship here five years ago; today I'm hiring an intern for my own team.",
        "My role at Kestrel keeps growing and our best quarter ended last week, so I'm hiring a product analyst.",
        "My role ended up much bigger this year: we are hiring a product associate in Lisbon.",
    ):
        assert set_aside_reason(post(text=text)) is None, text


def test_free_filters_keep_known_false_drops():
    assert set_aside_reason(post(authorHeadline="CPO | AI-first HR software")) is None
    assert set_aside_reason(post(text="Our client base is growing and I need a new teammate on my team.")) is None
    assert set_aside_reason(post(text="A client's problem last week showed me why I'm hiring for my team.")) is None
    assert set_aside_reason(post(text="I'm hiring for my team. Apply here: https://example.com/jobs/1")) is None
    agency = "I'm hiring for our client, a fintech scaling its product team in Milan."
    assert set_aside_reason(post(text=agency)) is None


def test_missing_author_type_with_profile_link_is_a_person():
    item = post(authorHeadline=None)
    del item["authorType"]
    assert set_aside_reason(item) is None
    assert parse_item(item, "x", "en").recruiter_title == ""
    # No type and no profile link: nothing says it is a person.
    assert set_aside_reason(post(authorType=None, authorLinkedinUrl="https://example.com/company/x")) == (
        "company pages"
    )
    assert set_aside_reason(post(authorType="Person ")) is None


# --- the search ---


def test_phrases_drop_repeats_keeping_the_first_spelling():
    assert phrases(["Product builder", "product builder", '"product builder"', "  product   builder ", "PM"]) == [
        "Product builder",
        "PM",
    ]
    assert phrases([]) == []


def test_repeated_phrases_are_searched_once():
    apify = FakeApify([])
    source, _ = make_source(apify, queries=["Product builder", "product builder", '"product builder"'])
    assert source.areas()[0].searches == 1
    result, _ = run_area(source)
    assert [payload["keywords"] for _, payload in apify.runs] == [[query("Product builder", "en")]]
    assert [s.phrase for s in result.searches] == ["Product builder"]


def test_search_area_runs_one_actor_run_per_phrase():
    apify = FakeApify(ITEMS)
    source, _ = make_source(apify)
    result, calls = run_area(source)

    assert [actor for actor, _ in apify.runs] == ["cornersight~linkedin-post-search"] * 2
    assert [payload for _, payload in apify.runs] == [
        {"keywords": [query(phrase, "en")], "datePosted": "PAST_WEEK", "sort": "RELEVANCE", "maxPosts": 25}
        for phrase in ("founder's associate", "product builder")
    ]
    assert result.complete and result.error is None
    assert result.billed == 2 * len(ITEMS)
    assert result.set_aside == {"company pages": 2, "recruiters": 2, "not about hiring": 2, "job lists": 2}
    assert [j.pk for j in result.jobs] == [MARA, TOMAS, SUNNIVA, GIULIA, ODD]  # one Job per post across both phrases
    assert result.searches == [
        SearchYield(phrase, "en", len(ITEMS), [MARA, TOMAS, SUNNIVA, GIULIA, ODD])
        for phrase in ("founder's associate", "product builder")
    ]
    assert [j.keyword for j in result.jobs] == ["founder's associate"] * 5  # the first phrase that found it
    assert calls == [(0, 2, 0), (1, 2, 5), (2, 2, 5)]


def test_search_area_uses_the_daily_period_and_the_post_limit():
    apify = FakeApify([])
    source, _ = make_source(apify, queries=["product builder"], max_posts_per_search=40)
    result, _ = run_area(source, window=25 * HOUR)
    assert apify.runs[0][1]["datePosted"] == "PAST_24_HOURS"
    assert apify.runs[0][1]["maxPosts"] == 40
    assert result.billed == 0 and result.jobs == [] and result.searches == [SearchYield("product builder", "en", 0, [])]


def test_search_area_lists_each_post_once_per_search_and_skips_non_items():
    apify = FakeApify([post(), "oops", None, post(), post(postUrn=None, postUrl="https://example.com/posts/x")])
    source, _ = make_source(apify, queries=["product builder"])
    result, _ = run_area(source)
    assert result.billed == 5
    assert [j.pk for j in result.jobs] == [MARA]
    assert result.searches[0].found == 5 and result.searches[0].passed == [MARA]


def test_search_area_one_item_that_breaks_costs_only_itself(monkeypatch):
    real = linkedin_posts.parse_item

    def parse(item, phrase, language):
        if item.get("authorName") == "Boom":
            raise ValueError("bad item")
        return real(item, phrase, language)

    monkeypatch.setattr(linkedin_posts, "parse_item", parse)
    apify = FakeApify([post(authorName="Boom"), post()])
    source, _ = make_source(apify, queries=["product builder"])
    result, _ = run_area(source)
    assert result.complete and result.billed == 2
    assert [j.pk for j in result.jobs] == [MARA]


def test_search_area_italian_runs_the_italian_template():
    apify = FakeApify([])
    source, _ = make_source(apify, queries=["product builder"], languages=("en", "it"))
    area = next(a for a in source.areas() if a.params["language"] == "it")
    source.search_area(area, 7 * DAY, lambda *a: None)
    assert apify.runs[0][1]["keywords"] == [query("product builder", "it")]


def test_apify_error_stops_the_area():
    later = [post(postUrn="urn:li:activity:1111111111111111111")]
    apify = FakeApify([post()], ApifyError("limit reached", kind="limit"), later)
    source, _ = make_source(apify, queries=["a", "b", "c"])
    result, calls = run_area(source)
    assert result.complete is False
    assert isinstance(result.error, ApifyError) and result.error.kind == "limit"
    assert len(apify.runs) == 2  # the third phrase is never run
    assert [j.pk for j in result.jobs] == [MARA] and result.billed == 1
    assert [s.phrase for s in result.searches] == ["a"]
    assert calls[-1] == (1, 3, 1)


def test_cancel_stops_before_the_next_search():
    apify = FakeApify([post()])
    source, cancel = make_source(apify)
    cancel.set()
    result, _ = run_area(source)
    assert apify.runs == [] and result.complete is False and result.error is None


# --- the areas ---


def test_areas_one_per_language():
    source, _ = make_source(FakeApify([]), languages=("en", "it"))
    assert source.name == POST_SOURCE
    assert source.areas() == [
        SearchArea("linkedin_posts:en", "LinkedIn posts, English", POST_SOURCE, 2, {"language": "en"}),
        SearchArea("linkedin_posts:it", "LinkedIn posts, Italian", POST_SOURCE, 2, {"language": "it"}),
    ]


def test_area_result_defaults_are_empty_for_other_sources():
    result = AreaResult(jobs=[], billed=0, complete=True)
    assert result.set_aside == {} and result.searches == []

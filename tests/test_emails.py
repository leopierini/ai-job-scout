"""The work-email lookup: profile slugs, free-mail domains, the tolerant parser and the one actor run."""

import json
from pathlib import Path

import pytest
from conftest import make_row

from jobscout import emails
from jobscout.emails import EMAIL_ACTOR, EMAIL_MODE, is_free_mail, look_up, profile_slug, work_email
from jobscout.errors import ApifyError
from jobscout.models import POST_SOURCE
from jobscout.sources.apify import LIMIT_MESSAGE

ITEMS = json.loads((Path(__file__).parent / "fixtures" / "email_items.json").read_text(encoding="utf-8"))


class FakeApify:
    """Stands in for ApifyClient: records every run and answers with `answer` (items, or an error to raise)."""

    def __init__(self, answer):
        self.answer = answer
        self.runs: list[tuple[str, dict]] = []

    def run_actor(self, actor, payload):
        self.runs.append((actor, payload))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def lead(job_id, author):
    return make_row(source=POST_SOURCE, job_id=job_id, recruiter_url=f"https://example.com/in/{author}")


def test_constants():
    assert EMAIL_ACTOR == "harvestapi~linkedin-profile-scraper"
    assert EMAIL_MODE == "Profile details + email search ($10 per 1k)"
    assert emails.EMAIL_PRICE_USD == 0.01


@pytest.mark.parametrize(
    ("url", "slug"),
    [
        ("https://example.com/in/mara-lindqvist", "mara-lindqvist"),
        ("https://www.example.com/in/Mara-Lindqvist/", "mara-lindqvist"),
        ("https://example.com/in/mara-lindqvist?miniProfileUrn=urn%3Ali%3Afs", "mara-lindqvist"),
        ("https://example.com/in/mara-lindqvist/?originalSubdomain=se", "mara-lindqvist"),
        ("https://example.com/in/in%C3%A9s-moreau", "inés-moreau"),
        ("https://example.com/company/kestrel-payments", ""),
        ("", ""),
    ],
)
def test_profile_slug(url, slug):
    assert profile_slug(url) == slug


def test_is_free_mail():
    for address in ("mara@gmail.com", "mara@hotmail.it", "mara@yahoo.co.uk", "mara@gmx.de", "mara@libero.it",
                    "mara@GMAIL.COM", "mara@yandex.ru", "mara@live.com", "mara@proton.me", "mara@web.de"):  # fmt: skip
        assert is_free_mail(address), address
    for address in ("mara@kestrel.example", "mara@gmail.example", "mara@mygmail.com"):
        assert not is_free_mail(address), address


def test_work_email_shapes():
    assert work_email({"email": "Mara@Kestrel.example "}) == "mara@kestrel.example"
    assert work_email({"emails": ["mara@kestrel.example"]}) == "mara@kestrel.example"
    assert work_email({"emails": [{"email": "mara@kestrel.example"}]}) == "mara@kestrel.example"
    assert work_email({"emailAddresses": [{"address": "mara@kestrel.example"}]}) == "mara@kestrel.example"
    assert work_email({"contact": {"workEmail": "mara@kestrel.example"}}) == "mara@kestrel.example"
    # Only personal addresses: none. A work address wins over a personal one, wherever it is in the list.
    assert work_email({"email": "mara@gmail.com"}) == ""
    assert work_email({"emails": ["mara@gmail.com", "mara@kestrel.example"]}) == "mara@kestrel.example"
    # Not an address, or not under an "email" key: ignored.
    assert work_email({"emailStatus": "not found", "emailVerified": True, "email": None}) == ""
    assert work_email({"emails": []}) == ""
    assert work_email({"website": "mara@kestrel.example"}) == ""
    assert work_email({}) == ""


def test_work_email_prefers_a_work_type_then_confidence():
    typed = {"emails": [{"email": "mara@lindqvist.example", "type": "personal"},
                        {"email": "mara@kestrel.example", "type": "work"}]}  # fmt: skip
    assert work_email(typed) == "mara@kestrel.example"
    sure = {"emails": [{"email": "m.lindqvist@kestrel.example", "confidence": 0.4},
                       {"email": "mara@kestrel.example", "confidence": 0.9}]}  # fmt: skip
    assert work_email(sure) == "mara@kestrel.example"
    # The first work address wins when nothing tells them apart.
    assert work_email({"emails": ["mara@kestrel.example", "m@kestrel.example"]}) == "mara@kestrel.example"


def test_work_email_reads_every_fixture_shape():
    assert [work_email(item) for item in ITEMS] == [
        "mara@kestrel.example", "tomas@fernhill.example", "ines@larchwood.example", "", "oskar@birchway.example",
    ]  # fmt: skip


def test_look_up_marks_every_row_sent():
    mara, jonas = lead("1", "mara-lindqvist"), lead("2", "jonas-ek")
    apify = FakeApify(ITEMS)
    assert look_up([mara, jonas], apify) == {mara.pk: "mara@kestrel.example", jonas.pk: ""}
    assert apify.runs == [(EMAIL_ACTOR, {"profileScraperMode": EMAIL_MODE, "urls": [mara.recruiter_url,
                                                                                  jonas.recruiter_url]})]  # fmt: skip


def test_look_up_matches_by_link_or_identifier():
    rows = [lead("1", "mara-lindqvist"), lead("2", "Tomas-Varga"), lead("3", "ines-moreau"), lead("4", "sunniva-dahl")]
    found = look_up(rows, FakeApify(ITEMS))
    assert list(found.values()) == ["mara@kestrel.example", "tomas@fernhill.example", "ines@larchwood.example", ""]


def test_look_up_sends_a_profile_once():
    first, second = lead("1", "mara-lindqvist"), lead("2", "mara-lindqvist")
    apify = FakeApify(ITEMS)
    assert look_up([first, second], apify) == {first.pk: "mara@kestrel.example", second.pk: "mara@kestrel.example"}
    assert apify.runs[0][1]["urls"] == [first.recruiter_url]
    assert emails.profiles_sent([first, second]) == 1


def test_look_up_tolerates_odd_items():
    mara = lead("1", "mara-lindqvist")
    odd = [None, "text", [], {"email": "mara@kestrel.example"}, {"linkedinUrl": 7, "email": ["x"]}]
    assert look_up([mara], FakeApify(odd)) == {mara.pk: ""}


def test_look_up_raises_apify_errors():
    with pytest.raises(ApifyError):
        look_up([lead("1", "mara-lindqvist")], FakeApify(ApifyError(LIMIT_MESSAGE, kind="limit")))

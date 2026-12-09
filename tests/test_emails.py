"""The work-email lookup: profile slugs, free-mail domains, the tolerant parser and the one actor run."""

import json
from pathlib import Path

import pytest
from conftest import make_row

from jobscout import emails
from jobscout.emails import EMAIL_ACTOR, EMAIL_MODE, is_free_mail, look_up, profile_slug, work_email
from jobscout.errors import ApifyError
from jobscout.models import POST_SOURCE
from jobscout.sources.apify import AUTH_MESSAGE, LIMIT_MESSAGE, TIMEOUT_MESSAGE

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


def test_live_is_free_mail_only_as_a_country_domain():
    for address in ("mara@live.com", "mara@live.it", "mara@live.co.uk", "mara@live.com.au", "mara@LIVE.NL"):
        assert is_free_mail(address), address
    for address in ("mara@live.example", "mara@livestream.example", "mara@live.kestrel.example"):
        assert not is_free_mail(address), address


def entry(address, **fields):
    """One entry of the actor's `emails` list, in its real shape (a deliverable work address unless told otherwise)."""
    return {"email": address, "deliverable": True, "catchAllDomain": False, "validEmailServer": True, "free": False,
            "status": "valid", "qualityScore": 90, **fields}  # fmt: skip


def test_work_email_shapes():
    assert work_email({"email": "Mara@Kestrel.example "}) == "mara@kestrel.example"
    assert work_email({"emails": ["mara@kestrel.example"]}) == "mara@kestrel.example"
    assert work_email({"emails": [{"email": "mara@kestrel.example"}]}) == "mara@kestrel.example"
    assert work_email({"emails": [entry("Mara@Kestrel.example ")]}) == "mara@kestrel.example"
    # Only personal addresses: none. A work address wins over a personal one, wherever it is in the list.
    assert work_email({"email": "mara@gmail.com"}) == ""
    assert work_email({"emails": ["mara@gmail.com", "mara@kestrel.example"]}) == "mara@kestrel.example"
    # Not an address, or not under `emails` / a top-level `email`: ignored.
    assert work_email({"emailStatus": "not found", "emailVerified": True, "email": None}) == ""
    assert work_email({"emails": []}) == ""
    assert work_email({"website": "mara@kestrel.example"}) == ""
    assert work_email({}) == ""


def test_work_email_reads_addresses_from_emails_and_email_only():
    for item in (
        {"emailAddresses": [{"address": "mara@kestrel.example"}]},
        {"contact": {"workEmail": "mara@kestrel.example"}},
        {"contact": {"email": "mara@kestrel.example"}},
        {"workEmail": "mara@kestrel.example"},
        {"professional_email": "mara@kestrel.example"},
        {"about": "Write to mara@kestrel.example", "moreProfiles": [{"email": "mara@kestrel.example"}]},
        {"emails": [{"workEmail": "mara@kestrel.example"}]},
        {"companyWebsites": [{"url": "https://kestrel.example", "email": "mara@kestrel.example"}]},
    ):
        assert work_email(item) == "", item


def test_work_email_drops_personal_undeliverable_and_invalid_entries():
    assert work_email({"emails": [entry("mara@kestrel.example", free=True)]}) == ""  # flagged free by the actor
    assert work_email({"emails": [entry("mara@gmail.com", free=False)]}) == ""  # free-mail domain, flag missed
    assert work_email({"emails": [entry("mara@kestrel.example", deliverable=False)]}) == ""
    assert work_email({"emails": [entry("mara@kestrel.example", status="invalid")]}) == ""
    assert work_email({"emails": [entry("mara@kestrel.example", status="INVALID")]}) == ""
    both = {"emails": [entry("mara@gmail.com", free=True), entry("mara@kestrel.example")]}
    assert work_email(both) == "mara@kestrel.example"
    # A missing flag is no reason to drop an address.
    assert work_email({"emails": [{"email": "mara@kestrel.example"}]}) == "mara@kestrel.example"
    none = {"email": "mara@kestrel.example", "free": None, "deliverable": None}
    assert work_email({"emails": [none]}) == "mara@kestrel.example"


def test_work_email_takes_plain_addresses_only():
    for bad in ("a@b.co?subject=hi", "mara@kestrel.example>", "<mara@kestrel.example>", "mara@kestrel",
                "mara@kestrel.example/x", "mara@kestrel.ex4mple", "mara@kestrel..example"):  # fmt: skip
        assert work_email({"email": bad}) == "", bad
    for good in ("mara.l+jobs@kestrel.example", "m_l%x-y@mail.kestrel-payments.example", "MARA@Kestrel.Example"):
        assert work_email({"email": good}) == good.lower(), good


def test_work_email_prefers_valid_then_quality_then_order():
    risky_sure = entry("o.lund@birchway.example", status="risky", qualityScore=99)
    valid = entry("oskar@birchway.example", qualityScore=80)
    assert work_email({"emails": [risky_sure, valid]}) == "oskar@birchway.example"
    better = entry("mara@kestrel.example", qualityScore=95)
    weaker = entry("m.lindqvist@kestrel.example", qualityScore=40)
    assert work_email({"emails": [weaker, better]}) == "mara@kestrel.example"
    # Nothing tells them apart (or no score at all): the first given.
    same = [entry("mara@kestrel.example"), entry("m@kestrel.example")]
    assert work_email({"emails": same}) == "mara@kestrel.example"
    bare = [{"email": "mara@kestrel.example"}, {"email": "m@kestrel.example"}]
    assert work_email({"emails": bare}) == "mara@kestrel.example"
    # An address with a score beats one without, a risky one still beats nothing.
    unscored, scored = {"email": "a@kestrel.example"}, entry("b@kestrel.example", qualityScore=1)
    assert work_email({"emails": [unscored, scored]}) == "b@kestrel.example"
    assert work_email({"emails": [entry("mara@kestrel.example", status="risky")]}) == "mara@kestrel.example"
    # Quality may arrive as a number in a string; anything else counts as no score.
    text = [entry("a@kestrel.example", qualityScore="x"), entry("b@kestrel.example", qualityScore="70")]
    assert work_email({"emails": text}) == "b@kestrel.example"


def test_work_email_reads_every_fixture_shape():
    assert [work_email(item) for item in ITEMS] == [
        "mara@kestrel.example", "", "", "", "oskar@birchway.example",
    ]  # fmt: skip


def test_look_up_marks_every_row_sent():
    mara, jonas = lead("1", "mara-lindqvist"), lead("2", "jonas-ek")
    apify = FakeApify(ITEMS)
    assert look_up([mara, jonas], apify) == {mara.pk: "mara@kestrel.example", jonas.pk: ""}
    assert apify.runs == [(EMAIL_ACTOR, {"profileScraperMode": EMAIL_MODE, "urls": [mara.recruiter_url,
                                                                                  jonas.recruiter_url]})]  # fmt: skip


def test_look_up_matches_by_link_or_identifier():
    rows = [lead("1", "mara-lindqvist"), lead("2", "Tomas-Varga"), lead("3", "ines-moreau"), lead("4", "sunniva-dahl"),
            lead("5", "oskar-lund")]  # fmt: skip
    found = look_up(rows, FakeApify(ITEMS))
    assert list(found.values()) == ["mara@kestrel.example", "", "", "", "oskar@birchway.example"]


@pytest.mark.parametrize("key", ["linkedinUrl", "publicIdentifier", "originalQuery"])
def test_look_up_matches_by_each_identity_key(key):
    mara = lead("1", "mara-lindqvist")
    value = "mara-lindqvist" if key == "publicIdentifier" else "https://example.com/in/Mara-Lindqvist/?x=1"
    item = {key: value, "emails": [entry("mara@kestrel.example")]}
    assert look_up([mara], FakeApify([item])) == {mara.pk: "mara@kestrel.example"}


def test_look_up_matches_a_profile_by_its_own_links_only():
    """The item for Mara names Tomas and Ines in its text and lists; it answers for Mara and nobody else."""
    mara, tomas, ines = lead("1", "mara-lindqvist"), lead("2", "tomas-varga"), lead("3", "ines-moreau")
    mara_item = ITEMS[0]
    assert "/in/tomas-varga" in json.dumps(mara_item) and "/in/ines-moreau" in json.dumps(mara_item)
    # Tomas and Ines were sent but only Mara's item came back: no answer for them, so nothing is marked for them.
    assert look_up([tomas], FakeApify([mara_item])) == {}
    assert look_up([tomas, ines], FakeApify([mara_item])) == {}
    # Alongside Mara's own, the others get their own item's answer, never Mara's.
    found = look_up([mara, tomas, ines], FakeApify([mara_item, ITEMS[1], ITEMS[2]]))
    assert found == {mara.pk: "mara@kestrel.example", tomas.pk: "", ines.pk: ""}
    # A nested or free-text link is no identity, even in a plain item.
    nested = {"linkedinUrl": "https://example.com/in/mara-lindqvist"}
    odd = {"about": "see https://example.com/in/mara-lindqvist", "profile": nested,
           "emails": [entry("mara@kestrel.example")]}  # fmt: skip
    assert look_up([mara], FakeApify([odd])) == {}


def test_look_up_sends_a_profile_once():
    first, second = lead("1", "mara-lindqvist"), lead("2", "mara-lindqvist")
    apify = FakeApify(ITEMS)
    assert look_up([first, second], apify) == {first.pk: "mara@kestrel.example", second.pk: "mara@kestrel.example"}
    assert apify.runs[0][1]["urls"] == [first.recruiter_url]
    assert emails.profiles_sent([first, second]) == 1


def test_look_up_tolerates_odd_items():
    mara = lead("1", "mara-lindqvist")
    odd = [None, "text", [], {"email": "mara@kestrel.example"}, {"linkedinUrl": 7, "email": ["x"]}]
    named = {"linkedinUrl": "https://example.com/in/mara-lindqvist", "emails": None}
    assert look_up([mara], FakeApify([*odd, named])) == {mara.pk: ""}


def test_look_up_without_any_item_answers_nothing():
    """No answer at all: nothing is marked, so the leads are tried again next run (the run is still paid)."""
    mara, jonas = lead("1", "mara-lindqvist"), lead("2", "jonas-ek")
    apify = FakeApify([])
    assert look_up([mara, jonas], apify) == {}
    assert len(apify.runs) == 1


def test_look_up_with_no_item_for_a_profile_sent_answers_nothing():
    mara = lead("1", "mara-lindqvist")
    others = [{"linkedinUrl": "https://example.com/in/oskar-lund", "email": "oskar@birchway.example"},
              None, {"email": "mara@kestrel.example"}]  # fmt: skip
    assert look_up([mara], FakeApify(others)) == {}


def test_settle_leaves_out_rows_that_need_no_lookup():
    no_link = make_row(source=POST_SOURCE, job_id="1", recruiter_url="https://example.com/company/kestrel-payments")
    seen = lead("2", "Mara-Lindqvist")
    seen_none = lead("3", "tomas-varga")
    new = lead("4", "ines-moreau")
    known = emails.known_emails([("https://example.com/in/mara-lindqvist/", "mara@kestrel.example"),
                                 ("https://example.com/in/tomas-varga", ""),
                                 ("https://example.com/company/x", "x@x.example")])  # fmt: skip
    assert known == {"mara-lindqvist": "mara@kestrel.example", "tomas-varga": ""}
    settled, to_send = emails.settle([no_link, seen, seen_none, new], known)
    assert settled == {no_link.pk: "", seen.pk: "mara@kestrel.example", seen_none.pk: ""}
    assert to_send == [new]


def test_known_emails_prefers_a_found_address():
    pairs = [("https://example.com/in/mara-lindqvist", ""), ("https://example.com/in/mara-lindqvist", "m@k.example"),
             ("https://example.com/in/mara-lindqvist", "")]  # fmt: skip
    assert emails.known_emails(pairs) == {"mara-lindqvist": "m@k.example"}


def test_a_row_without_a_profile_slug_is_never_sent():
    no_slug = make_row(source=POST_SOURCE, job_id="1", recruiter_url="https://example.com/company/kestrel-payments")
    mara = lead("2", "mara-lindqvist")
    apify = FakeApify(ITEMS)
    assert look_up([no_slug, mara], apify) == {no_slug.pk: "", mara.pk: "mara@kestrel.example"}
    assert apify.runs[0][1]["urls"] == [mara.recruiter_url]
    assert emails.profiles_sent([no_slug, mara]) == 1


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ApifyError(LIMIT_MESSAGE, kind="limit"), "Apify monthly limit reached"),
        (ApifyError(AUTH_MESSAGE, kind="auth"), "Apify rejected the token"),
        (ApifyError(TIMEOUT_MESSAGE, kind="other"), "the email actor failed; tried again next run"),
        (ApifyError("Apify request failed (HTTP 500).", kind="other"), "the email actor failed; tried again next run"),
    ],
)
def test_lookup_error_has_its_own_wording(error, message):
    assert emails.lookup_error(error) == message


def test_look_up_raises_apify_errors():
    with pytest.raises(ApifyError):
        look_up([lead("1", "mara-lindqvist")], FakeApify(ApifyError(LIMIT_MESSAGE, kind="limit")))

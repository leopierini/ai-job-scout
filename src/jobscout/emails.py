"""A work email for the best hiring-post leads: one run of a LinkedIn profile actor per Save.

The actor returns one item per profile. It is matched to a lead by the slug of its own profile link only
(`linkedinUrl`, `publicIdentifier`, `originalQuery`): the other links in an item belong to other people. Its
addresses are the objects of `emails` ({"email", "deliverable", "free", "status", "qualityScore", ...}); a plain
string or a list of strings (and a top-level `email` string) are read too, in case the actor's shape drifts. Only
work addresses that can be delivered are kept.
"""

import re
from typing import Protocol
from urllib.parse import unquote

from jobscout.errors import ApifyError
from jobscout.models import JobRow

EMAIL_ACTOR = "harvestapi~linkedin-profile-scraper"
EMAIL_MODE = "Profile details + email search ($10 per 1k)"
EMAIL_PRICE_USD = 0.01  # per profile sent, whether or not an email is found

_FREE_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "msn.com", "icloud.com", "me.com", "mac.com", "aol.com",
    "proton.me", "protonmail.com", "web.de", "libero.it", "virgilio.it", "tiscali.it", "alice.it", "tim.it",
    "mail.ru", "zoho.com",
})  # fmt: skip
_FREE_PREFIXES = ("hotmail.", "yahoo.", "gmx.", "yandex.")  # any country's domain: hotmail.it, yahoo.co.uk
_FREE_LIVE = re.compile(r"live\.(?:[a-z]{2,3}|(?:co|com)\.[a-z]{2})")  # live.com, live.it, live.co.uk; not live.example
# A plain address only: nothing that could carry a query (?subject=) into a mailto: link or Notion.
_ADDRESS = re.compile(r"[a-z0-9._%+-]+@(?:[a-z0-9-]+\.)+[a-z]{2,}", re.IGNORECASE)
_SLUG = re.compile(r"/in/([^/?#\s]+)", re.IGNORECASE)


class Actor(Protocol):
    def run_actor(self, actor: str, payload: dict) -> list[dict]: ...


def profile_slug(url: str) -> str:
    """"mara-lindqvist" from ".../in/Mara-Lindqvist/?x=1": lower-cased, decoded; "" for a link with no /in/ part."""
    match = _SLUG.search(url or "")
    return unquote(match.group(1)).strip().lower() if match else ""


def is_free_mail(address: str) -> bool:
    domain = address.rsplit("@", 1)[-1].strip().lower()
    return domain in _FREE_DOMAINS or domain.startswith(_FREE_PREFIXES) or bool(_FREE_LIVE.fullmatch(domain))


def work_email(item: dict) -> str:
    """The item's best work address, trimmed and lower-cased; "" when it has none to use.

    Left out: an address the actor calls free (or whose domain is a free-mail one), one it calls undeliverable or
    invalid. Of the rest a "valid" one comes first, then the higher qualityScore, then the first given."""
    found = [e for e in _entries(item.get("email")) + _entries(item.get("emails")) if _usable(e)]
    if not found:
        return ""
    best = min(enumerate(found), key=lambda e: (e[1][1] != "valid", -e[1][2], e[0]))
    return best[1][0]


def _entries(value: object) -> list[tuple[str, str, float, bool]]:
    """(address, status, quality, ok) for each address in a string, a list of strings or a list of the actor's
    objects. `ok` is False for an entry the actor flags as free-mail or not deliverable. Anything else: none."""
    if isinstance(value, str | dict):
        value = [value]
    if not isinstance(value, list):
        return []
    entries = []
    for v in value:
        fields = v if isinstance(v, dict) else {"email": v}
        raw = fields.get("email")
        address = raw.strip().lower() if isinstance(raw, str) else ""
        if not _ADDRESS.fullmatch(address):
            continue
        status = fields.get("status")
        status = status.strip().lower() if isinstance(status, str) else ""
        ok = fields.get("free") is not True and fields.get("deliverable") is not False and status != "invalid"
        entries.append((address, status, _quality(fields.get("qualityScore")), ok))
    return entries


def _usable(entry: tuple[str, str, float, bool]) -> bool:
    return entry[3] and not is_free_mail(entry[0])


def _quality(value: object) -> float:
    """The actor's qualityScore as a number; -1 when absent or not a number (below every real score)."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return -1.0
    try:
        return float(value)
    except ValueError:
        return -1.0


def _item_slugs(item: dict) -> set[str]:
    """The slugs of the profile an item is about: its own link, its identifier and the input that produced it.
    Never a link found elsewhere in the item (related profiles, recommendations, free text)."""
    slugs: set[str] = set()
    for key in ("linkedinUrl", "originalQuery"):
        value = item.get(key)
        if isinstance(value, str) and (slug := profile_slug(value)):
            slugs.add(slug)
    identifier = item.get("publicIdentifier")
    if isinstance(identifier, str) and identifier.strip():
        slugs.add(profile_slug(identifier) or unquote(identifier).strip().lower())
    return slugs


def _profiles(rows: list[JobRow]) -> dict[str, str]:
    """One link per profile (two leads by the same person are one profile): slug -> link. A row whose link has
    no /in/ slug is left out: no answer could ever be matched to it."""
    links: dict[str, str] = {}
    for r in rows:
        if slug := profile_slug(r.recruiter_url):
            links.setdefault(slug, r.recruiter_url)
    return links


def profiles_sent(rows: list[JobRow]) -> int:
    """How many profiles `look_up` sends (and Apify bills) for these rows."""
    return len(_profiles(rows))


def known_emails(checked: list[tuple[str, str]]) -> dict[str, str]:
    """slug -> email ("" when none was found) from (profile link, email) of leads already looked up. A found
    address wins over a lookup of the same profile that found none."""
    known: dict[str, str] = {}
    for url, email in checked:
        if (slug := profile_slug(url)) and not known.get(slug):
            known[slug] = email
    return known


def settle(rows: list[JobRow], known: dict[str, str]) -> tuple[dict[str, str], list[JobRow]]:
    """Split the candidates into ({pk: email}) settled without paying, and the rows to send. A row with no /in/
    slug gets "" (it can never be matched); a profile already looked up gets that lookup's email (maybe "")."""
    settled: dict[str, str] = {}
    to_send: list[JobRow] = []
    for r in rows:
        slug = profile_slug(r.recruiter_url)
        if not slug:
            settled[r.pk] = ""
        elif slug in known:
            settled[r.pk] = known[slug]
        else:
            to_send.append(r)
    return settled, to_send


def look_up(rows: list[JobRow], apify: Actor) -> dict[str, str]:
    """One actor run for the rows' profiles: {pk: work email or ""} for every row, matched or not, once the actor
    answered for at least one profile sent. {} when it gave no usable answer (no item, or none for a profile sent):
    nothing should be marked, so the leads are tried again. Rows without a /in/ slug are never sent and get "".
    Raises ApifyError (nothing is looked up)."""
    links = _profiles(rows)
    if not links:
        return {r.pk: "" for r in rows}
    items = apify.run_actor(EMAIL_ACTOR, {"profileScraperMode": EMAIL_MODE, "urls": list(links.values())})
    answered: set[str] = set()
    by_slug: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        slugs = _item_slugs(item) & links.keys()
        answered |= slugs
        if slugs and (email := work_email(item)):
            for slug in slugs:
                by_slug.setdefault(slug, email)
    if not answered:
        return {}
    return {r.pk: by_slug.get(profile_slug(r.recruiter_url), "") for r in rows}


def lookup_error(exc: ApifyError) -> str:
    """A short wording of an Apify error for the Save message's "email lookup: …" part."""
    if exc.kind == "limit":
        return "Apify monthly limit reached"
    if exc.kind == "auth":
        return "Apify rejected the token"
    return "the email actor failed; tried again next run"

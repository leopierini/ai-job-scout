"""A work email for the best hiring-post leads: one run of a LinkedIn profile actor per Save.

The actor's output is read tolerantly: an item is matched to a lead by the profile slug in any of its links or
identifiers, and its addresses are read under any key whose name contains "email" (a string, a list of strings
or a list of objects). Only work addresses are kept: a free-mail domain is discarded.
"""

import re
from collections.abc import Iterator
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
_IDENTIFIER_KEYS = {"publicidentifier", "public_identifier", "publicid", "identifier", "username", "vanityname"}
_WORK_TYPES = ("work", "professional", "business")
_MAX_DEPTH = 6  # how deep addresses are looked for in an item; real items are two or three levels deep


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
    """The item's best work address, trimmed and lower-cased; "" when it has none (or only personal ones).

    A work-typed address comes before an untyped one and a personal-typed one last; then the more confident;
    then the first given."""
    found = [(a, kind, conf) for a, kind, conf in _addresses(item, False, "", None, 0) if not is_free_mail(a)]
    if not found:
        return ""
    rank = {"work": 0, "": 1, "personal": 2}
    best = min(enumerate(found), key=lambda e: (rank[e[1][1]], -(e[1][2] if e[1][2] is not None else -1.0), e[0]))
    return best[1][0]


def _addresses(
    value: object, under_email: bool, kind: str, confidence: float | None, depth: int
) -> Iterator[tuple[str, str, float | None]]:
    """(address, "work" | "personal" | "", confidence) for every address under a key that names an email."""
    if depth > _MAX_DEPTH:
        return
    if isinstance(value, str):
        address = value.strip().lower()
        if under_email and _ADDRESS.fullmatch(address):
            yield address, kind, confidence
    elif isinstance(value, list):
        for v in value:
            yield from _addresses(v, under_email, kind, confidence, depth + 1)
    elif isinstance(value, dict):
        kind = _kind(value.get("type")) or kind
        confidence = _confidence(value.get("confidence"), confidence)
        for key, v in value.items():
            name = str(key).lower()
            yield from _addresses(v, under_email or "email" in name, _kind(name) or kind, confidence, depth + 1)


def _kind(label: object) -> str:
    """"work" or "personal" from an entry's type ("Work", "professional") or a key ("workEmail"); else ""."""
    if not isinstance(label, str):
        return ""
    label = label.lower()
    if any(w in label for w in _WORK_TYPES):
        return "work"
    return "personal" if "personal" in label or "private" in label else ""


def _confidence(value: object, default: float | None) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _item_slugs(item: dict) -> set[str]:
    """The profile slugs an item names: in any link of its own or of a dict one level down, or an identifier."""
    slugs: set[str] = set()
    values = list(item.items())
    values += [kv for v in item.values() if isinstance(v, dict) for kv in v.items()]
    for key, value in values:
        if not isinstance(value, str):
            continue
        if slug := profile_slug(value):
            slugs.add(slug)
        elif str(key).lower() in _IDENTIFIER_KEYS and value.strip():
            slugs.add(unquote(value).strip().lower())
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

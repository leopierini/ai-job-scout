"""A work email for the best hiring-post leads: one run of a LinkedIn profile actor per Save.

The actor's output is read tolerantly: an item is matched to a lead by the profile slug in any of its links or
identifiers, and its addresses are read under any key whose name contains "email" (a string, a list of strings
or a list of objects). Only work addresses are kept: a free-mail domain is discarded.
"""

import re
from collections.abc import Iterator
from typing import Protocol
from urllib.parse import unquote

from jobscout.models import JobRow

EMAIL_ACTOR = "harvestapi~linkedin-profile-scraper"
EMAIL_MODE = "Profile details + email search ($10 per 1k)"
EMAIL_PRICE_USD = 0.01  # per profile sent, whether or not an email is found

_FREE_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "msn.com", "icloud.com", "me.com", "mac.com", "aol.com",
    "proton.me", "protonmail.com", "web.de", "libero.it", "virgilio.it", "tiscali.it", "alice.it", "tim.it",
    "mail.ru", "zoho.com",
})  # fmt: skip
_FREE_PREFIXES = ("hotmail.", "live.", "yahoo.", "gmx.", "yandex.")  # any country's domain: hotmail.it, yahoo.co.uk
_ADDRESS = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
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
    return domain in _FREE_DOMAINS or domain.startswith(_FREE_PREFIXES)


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
    """One link per profile (two leads by the same person are one profile): slug (or link) -> link."""
    links: dict[str, str] = {}
    for r in rows:
        links.setdefault(profile_slug(r.recruiter_url) or r.recruiter_url, r.recruiter_url)
    return links


def profiles_sent(rows: list[JobRow]) -> int:
    """How many profiles `look_up` sends (and Apify bills) for these rows."""
    return len(_profiles(rows))


def look_up(rows: list[JobRow], apify: Actor) -> dict[str, str]:
    """One actor run for the rows' profiles: {pk: work email or ""} for every row sent, matched or not.
    Raises ApifyError (nothing is looked up)."""
    links = _profiles(rows)
    items = apify.run_actor(EMAIL_ACTOR, {"profileScraperMode": EMAIL_MODE, "urls": list(links.values())})
    by_slug: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        if not (email := work_email(item)):
            continue
        for slug in _item_slugs(item):
            by_slug.setdefault(slug, email)
    return {r.pk: by_slug.get(profile_slug(r.recruiter_url), "") for r in rows}

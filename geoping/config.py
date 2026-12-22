"""Configuration constants, Business model, and text/geo normalization helpers for geoping."""

from __future__ import annotations

import dataclasses
import math
import re
import urllib.parse
from typing import Any, Iterable

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
USER_AGENT = "geoping-local-businesses/0.1 (+local prospect research; one-page fetch only)"

# Presets are intentionally broad. Filter/rank after collection.
PRESET_QUERIES: dict[str, list[str]] = {
    "b2b": [
        '["office"]["name"]',
        '["craft"]["name"]',
        '["shop"~"^(computer|copyshop|doityourself|hardware|trade|paint|car_repair|electronics|vacuum_cleaner|printer_ink|industrial_supplies)$"]["name"]',
        '["amenity"~"^(bank|clinic|doctors|dentist|veterinary|pharmacy)$"]["name"]',
        '["man_made"="works"]["name"]',
    ],
    "trades": [
        '["craft"]["name"]',
        '["shop"~"^(hardware|doityourself|trade|paint|car_repair|tyres|garden_centre|tool_hire)$"]["name"]',
        '["office"~"^(construction_company|company|engineer|architect)$"]["name"]',
    ],
    "professional": [
        '["office"]["name"]',
        '["amenity"~"^(bank|clinic|doctors|dentist|veterinary)$"]["name"]',
    ],
    "all": [
        '["shop"]["name"]',
        '["office"]["name"]',
        '["craft"]["name"]',
        '["amenity"~"^(restaurant|cafe|bar|pub|fast_food|bank|clinic|doctors|dentist|veterinary|pharmacy|library|school)$"]["name"]',
        '["tourism"~"^(hotel|motel|guest_house)$"]["name"]',
    ],
}

EMAIL_RE = re.compile(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.I)
PHONE_KEYS = ("contact:phone", "phone", "telephone")
WEBSITE_KEYS = ("contact:website", "website", "url")
EMAIL_KEYS = ("contact:email", "email")

# Residential leasing filter — name tokens that mark apartment/leasing offices.
RESIDENTIAL_NAME_RE = re.compile(
    r"\b(apartment|apartments|apts|leasing\s+office|lease\s+office|loft|lofts|"
    r"residences?|flats?|condos?|townhomes?|living\s+at|suites?\s+at|"
    r"at\s+\w+\s+(?:apartment|leasing|residence)|"
    r"(?:north|south|east|west|lake|park|hill|creek|ridge|view|place|pointe?)\s+"
    r"(?:apartment|apartments|leasing|residences?))\b",
    re.I,
)

# Domain hijack signals matched against the fetched homepage title.
HIJACK_RE = re.compile(
    r"(?:"
    r"\b(?:toto|togel|judi|slot|casino|poker|betting|sbobet|bandar\s+\w+|taruhan|sicbo|baccarat|"
    r"online\s+terbaik|terpercaya|terbaik|resmi|agen\s+\w+)\b"
    r"|domain\s+for\s+sale|buy\s+this\s+domain|parked\s+by|this\s+domain\s+is\s+for\s+sale"
    r"|hugedomains|sedo\.com|afternic|dan\.com|namecheap\s+parking|godaddy\s+parked"
    r"|\bescort\b|\bxxx\b|\bporn\b"
    r")",
    re.I,
)

EPILOG = """
examples:
  # B2B leads around Austin downtown, 8km, check up to 80 homepages:
  %(prog)s --lat 30.2672 --lon -97.7431 --radius-m 8000 --preset b2b --target leads --max-http 80 --verbose

  # Trades near same origin, 5km, standard run:
  %(prog)s --lat 30.2672 --lon -97.7431 --radius-m 5000 --preset trades --target leads --verbose

  # Professional offices, DNS-only (fast, no HTTP fetches):
  %(prog)s --lat 30.2672 --lon -97.7431 --radius-m 5000 --preset professional --dns-only --verbose

  # All business types, doc-rescue scoring, no HTTP at all:
  %(prog)s --lat 30.2672 --lon -97.7431 --preset all --target doc_rescue --no-http

presets:
  b2b          offices, crafts, trades, banks, clinics, industrial
  trades       crafts, hardware, car repair, construction, architects
  professional offices, medical, dental, veterinary, banks
  all          shops, offices, crafts, amenities, hotels

targets:
  leads        ranked prospect list / cold outreach
  doc_rescue   businesses likely needing manuals or document cleanup
  web_audit    businesses with website pain signals
  career_scan  companies likely to post jobs

dns-only vs no-http:
  --dns-only   resolve each domain (fast); skip all HTTP fetches
  --no-http    same speed; functionally identical (kept for backward compat)

filtering:
  --filter-res drop residential apartment/leasing-office entries before scoring;
               removes the common "office:yes + 403 Cloudflare" false-positive cluster

domain hijack detection:
  After each homepage fetch, the title is scanned for gambling, parked-domain,
  adult, and foreign-spam signals. Hijacked domains get +35 score and a
  DOMAIN HIJACKED label in lead_angle and the hijack_signal CSV column.
"""


@dataclasses.dataclass
class Business:
    osm_type: str
    osm_id: int
    name: str
    lat: float | None
    lon: float | None
    category_key: str
    category_value: str
    address: str
    phone: str
    email: str
    website: str
    distance_m: int | None
    tags_json: str

    http_status: str = ""
    final_url: str = ""
    homepage_title: str = ""
    homepage_email: str = ""
    domain: str = ""
    dns_ok: str = ""
    hijack_signal: str = ""
    lead_score: int = 0
    lead_angle: str = ""


def clean_ws(s: Any) -> str:
    """Collapse internal whitespace and strip ends."""
    if not s:
        return ""
    return re.sub(r"\s+", " ", str(s)).strip()


def pick(tags: dict[str, Any], keys: Iterable[str]) -> str:
    """Return the first non-empty cleaned tag value among `keys`."""
    for key in keys:
        val = clean_ws(tags.get(key))
        if val:
            return val
    return ""


def normalize_website(url: str) -> str:
    """Normalize a website URL, allowing only http and https schemes."""
    cleaned = clean_ws(url)
    if not cleaned:
        return ""
    if cleaned.startswith("//"):
        cleaned = "https:" + cleaned
    elif re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", cleaned):
        pass
    elif re.match(r"^[a-zA-Z][a-zA-Z0-9+-]*:", cleaned):
        # Reject non-HTTP URI schemes such as javascript:, mailto:, data:, tel:
        return ""
    else:
        cleaned = "https://" + cleaned
    parsed = urllib.parse.urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        return ""
    try:
        _ = parsed.port
    except ValueError:
        return ""
    return urllib.parse.urlunsplit((scheme, parsed.netloc, parsed.path or "/", parsed.query, ""))


def domain_of(url: str) -> str:
    """Extract lowercase hostname (without port or leading www.) from a URL."""
    if not url:
        return ""
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def address_from_tags(tags: dict[str, Any]) -> str:
    """Build a human-readable address string from OSM addr:* tags."""
    full = clean_ws(tags.get("addr:full"))
    if full:
        return full
    parts: list[str] = []
    house = clean_ws(tags.get("addr:housenumber"))
    street = clean_ws(tags.get("addr:street"))
    if house or street:
        parts.append(clean_ws(f"{house} {street}"))
    for key in ("addr:city", "addr:state", "addr:postcode"):
        val = clean_ws(tags.get(key))
        if val:
            parts.append(val)
    return ", ".join(p for p in parts if p)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
    """Great-circle distance between two WGS84 points in integer meters."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    a = min(1.0, max(0.0, a))
    return int(round(r * 2 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))))


def primary_category(tags: dict[str, Any]) -> tuple[str, str]:
    """Select the primary OSM category key/value pair for a business."""
    for key in ("office", "craft", "shop", "amenity", "tourism", "man_made", "industrial"):
        val = clean_ws(tags.get(key))
        if val:
            return key, val
    return "", ""

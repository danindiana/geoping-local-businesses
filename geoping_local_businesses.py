#!/usr/bin/env python3
"""
geoping_local_businesses.py

API-key-free local business geofence scanner:
  1. Query OpenStreetMap/Overpass for named local business-like places near lat/lon.
  2. Normalize website/phone/address fields.
  3. Lightly HTTP-check one homepage per business when available.
  4. Score/rank leads for small paid artifacts: lead CSVs, doc rescue, local audits.
  5. Write CSV + Markdown summary.

Ethics / load:
  - Uses Overpass politely: one query per run.
  - Fetches at most one homepage per business, with delay and timeout.
  - Does not crawl entire websites.

Python: 3.10+ recommended. Stdlib only.
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import datetime as dt
import html
import json
import math
import os
import random
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any, Iterable

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
USER_AGENT = "geoping-local-businesses/0.1 (+local prospect research; one-page fetch only)"

# Presets are intentionally broad. Filter/rank after collection.
PRESET_QUERIES = {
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
PHONE_KEYS = ["contact:phone", "phone", "telephone"]
WEBSITE_KEYS = ["contact:website", "website", "url"]
EMAIL_KEYS = ["contact:email", "email"]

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


class TitleParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_title = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "title":
            self.in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self.in_title = False

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.parts.append(data)

    @property
    def title(self) -> str:
        return clean_ws(html.unescape(" ".join(self.parts)))[:180]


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


def clean_ws(s: str | None) -> str:
    if not s:
        return ""
    return re.sub(r"\s+", " ", str(s)).strip()


def pick(tags: dict[str, Any], keys: Iterable[str]) -> str:
    for k in keys:
        v = clean_ws(tags.get(k))
        if v:
            return v
    return ""


def normalize_website(url: str) -> str:
    url = clean_ws(url)
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
        url = "https://" + url
    parsed = urllib.parse.urlsplit(url)
    if not parsed.netloc:
        return ""
    # Drop fragments, keep path/query if user supplied them.
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path or "/", parsed.query, ""))


def domain_of(url: str) -> str:
    if not url:
        return ""
    host = urllib.parse.urlsplit(url).netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def address_from_tags(tags: dict[str, Any]) -> str:
    full = clean_ws(tags.get("addr:full"))
    if full:
        return full
    parts = []
    house = clean_ws(tags.get("addr:housenumber"))
    street = clean_ws(tags.get("addr:street"))
    if house or street:
        parts.append(clean_ws(f"{house} {street}"))
    for key in ["addr:city", "addr:state", "addr:postcode"]:
        v = clean_ws(tags.get(key))
        if v:
            parts.append(v)
    return ", ".join([p for p in parts if p])


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return int(round(r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))))


def overpass_query(lat: float, lon: float, radius_m: int, preset: str, limit: int) -> str:
    filters = PRESET_QUERIES[preset]
    body = []
    for f in filters:
        for kind in ["node", "way", "relation"]:
            body.append(f"  {kind}(around:{radius_m},{lat},{lon}){f};")
    # qt = faster geometry order; center gives lat/lon for ways/relations.
    return "\n".join([
        "[out:json][timeout:80];",
        "(",
        *body,
        ");",
        f"out center tags qt {limit};",
    ])


def post_overpass(query: str, timeout: int) -> dict[str, Any]:
    data = urllib.parse.urlencode({"data": query}).encode()
    req = urllib.request.Request(
        OVERPASS_URL,
        data=data,
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8", errors="replace"))


def element_latlon(el: dict[str, Any]) -> tuple[float | None, float | None]:
    if "lat" in el and "lon" in el:
        return float(el["lat"]), float(el["lon"])
    c = el.get("center") or {}
    if "lat" in c and "lon" in c:
        return float(c["lat"]), float(c["lon"])
    return None, None


def primary_category(tags: dict[str, Any]) -> tuple[str, str]:
    for k in ["office", "craft", "shop", "amenity", "tourism", "man_made", "industrial"]:
        v = clean_ws(tags.get(k))
        if v:
            return k, v
    return "", ""


def parse_businesses(payload: dict[str, Any], origin_lat: float, origin_lon: float) -> list[Business]:
    seen: set[str] = set()
    out: list[Business] = []
    for el in payload.get("elements", []):
        tags = el.get("tags") or {}
        name = clean_ws(tags.get("name"))
        if not name:
            continue
        lat, lon = element_latlon(el)
        cat_k, cat_v = primary_category(tags)
        website = normalize_website(pick(tags, WEBSITE_KEYS))
        email_addr = pick(tags, EMAIL_KEYS)
        phone = pick(tags, PHONE_KEYS)
        address = address_from_tags(tags)
        sig = "|".join([name.lower(), address.lower(), website.lower(), cat_k, cat_v])
        if sig in seen:
            continue
        seen.add(sig)
        dist = haversine_m(origin_lat, origin_lon, lat, lon) if lat is not None and lon is not None else None
        out.append(Business(
            osm_type=str(el.get("type", "")),
            osm_id=int(el.get("id", 0)),
            name=name,
            lat=lat,
            lon=lon,
            category_key=cat_k,
            category_value=cat_v,
            address=address,
            phone=phone,
            email=email_addr,
            website=website,
            distance_m=dist,
            tags_json=json.dumps(tags, ensure_ascii=False, sort_keys=True),
        ))
    return out


def fetch_homepage(url: str, timeout: int, max_bytes: int = 256_000) -> tuple[str, str, str, str]:
    """Return status, final_url, title, first_email. Never raises."""
    if not url:
        return "", "", "", ""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            status = str(getattr(resp, "status", ""))
            final_url = resp.geturl()
            ctype = resp.headers.get("Content-Type", "")
            raw = resp.read(max_bytes)
        text = raw.decode("utf-8", errors="replace")
        title = ""
        if "html" in ctype.lower() or "<html" in text[:1000].lower() or "<title" in text[:2000].lower():
            parser = TitleParser()
            parser.feed(text[:200_000])
            title = parser.title
        emails = EMAIL_RE.findall(text)
        # Avoid common false positives from JS/vendor blobs.
        email_addr = ""
        for e in emails:
            e = e.strip(" .,:;()[]{}<>\"'")
            if not re.search(r"(example\.com|schema\.org|w3\.org|sentry\.io)", e, re.I):
                email_addr = e
                break
        return status, final_url, title, email_addr
    except urllib.error.HTTPError as e:
        return str(e.code), getattr(e, "url", url), "", ""
    except Exception as e:
        return f"ERR:{type(e).__name__}", "", "", ""


def dns_check(domain: str, timeout: float = 3.0) -> str:
    if not domain:
        return ""
    old_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(timeout)
    try:
        socket.getaddrinfo(domain, 443)
        return "ok"
    except Exception:
        return "fail"
    finally:
        socket.setdefaulttimeout(old_timeout)


def is_residential_leasing(b: Business) -> bool:
    """True if this OSM entry looks like a residential apartment/leasing office."""
    name_lc = b.name.lower()
    # Explicit residential category values.
    if b.category_key == "office" and b.category_value in {"residential", "apartment"}:
        return True
    # Name contains residential tokens.
    if RESIDENTIAL_NAME_RE.search(b.name):
        return True
    # office:yes entries whose name ends with " office" and contains a residential word.
    if b.category_key == "office" and b.category_value == "yes":
        if name_lc.endswith(" office") and any(
            tok in name_lc for tok in ("apartment", "apt", "loft", "residence", "leasing", "condo")
        ):
            return True
    return False


def detect_domain_hijack(b: Business) -> str:
    """Return a short hijack-signal label if the homepage title looks squatted/hijacked, else ''."""
    title = b.homepage_title or ""
    if not title or b.http_status != "200":
        return ""
    m = HIJACK_RE.search(title)
    if not m:
        return ""
    matched = m.group(0).strip()[:40]
    # Confirm title shares no significant word with the business name (avoids false positives
    # on businesses that legitimately use these words).
    name_words = set(re.findall(r"[a-z]{4,}", b.name.lower()))
    title_words = set(re.findall(r"[a-z]{4,}", title.lower()))
    if name_words & title_words:
        return ""
    return matched


def score_business(b: Business, target: str) -> tuple[int, str]:
    score = 0
    angles: list[str] = []

    # Domain hijack is an urgent, high-value signal regardless of other factors.
    if b.hijack_signal:
        score += 35
        angles.append(f"DOMAIN HIJACKED: '{b.hijack_signal}'")

    # Contactability.
    if b.phone:
        score += 10
    if b.email or b.homepage_email:
        score += 12
    if b.website:
        score += 8
    else:
        score += 18
        angles.append("no visible website in map data")

    # B2B-ish categories get priority.
    cat = f"{b.category_key}:{b.category_value}".lower()
    b2b_terms = [
        "office", "company", "construction", "engineer", "architect", "accountant", "lawyer",
        "craft", "plumber", "electrician", "hvac", "carpenter", "computer", "copyshop",
        "hardware", "trade", "industrial", "works", "car_repair", "clinic", "veterinary",
    ]
    if any(t in cat for t in b2b_terms):
        score += 20

    # Website pain signals.
    status = b.http_status
    if status.startswith("ERR") or status in {"404", "403", "500", "502", "503", "504"}:
        score += 18
        angles.append(f"website/check issue {status}")
    elif status.startswith("2"):
        score += 6
    elif status.startswith("3"):
        score += 4

    title = (b.homepage_title or "").lower()
    if b.website and not b.homepage_title and b.http_status:
        score += 8
        angles.append("homepage title missing/unclear")
    if any(x in title for x in ["coming soon", "under construction", "403 forbidden", "index of"]):
        score += 20
        angles.append("weak homepage signal")

    # Target-specific nudges.
    t = target.lower()
    if t == "leads":
        if b.phone or b.email or b.homepage_email:
            score += 10
        if b.distance_m is not None and b.distance_m < 8000:
            score += 4
    elif t == "doc_rescue":
        if any(x in cat for x in ["craft", "industrial", "works", "computer", "copyshop", "hardware", "clinic"]):
            score += 12
            angles.append("likely operational/manual/documentation burden")
    elif t == "web_audit":
        if b.website:
            score += 12
        if angles:
            score += 10
    elif t == "career_scan":
        if "office" in cat or "company" in cat:
            score += 12
        if b.website:
            score += 8

    if not angles:
        if t == "leads":
            angles.append("candidate for ranked prospect list / outreach sample")
        elif t == "doc_rescue":
            angles.append("candidate for operator-guide or document-cleanup offer")
        elif t == "web_audit":
            angles.append("candidate for tiny website/contactability audit")
        else:
            angles.append("candidate for local business intelligence sample")

    # Mild distance preference.
    if b.distance_m is not None:
        score += max(0, 10 - int(b.distance_m / 2000))

    return score, "; ".join(angles[:3])


def enrich(businesses: list[Business], args: argparse.Namespace) -> None:
    to_fetch = [b for b in businesses if b.website]
    if args.no_http or args.dns_only:
        for b in businesses:
            b.domain = domain_of(b.website)
            b.dns_ok = dns_check(b.domain) if b.domain else ""
            b.lead_score, b.lead_angle = score_business(b, args.target)
        return

    random.shuffle(to_fetch)
    fetch_count = 0
    for i, b in enumerate(to_fetch, 1):
        if fetch_count >= args.max_http:
            break
        b.domain = domain_of(b.website)
        b.dns_ok = dns_check(b.domain) if b.domain else ""
        status, final_url, title, email_addr = fetch_homepage(b.website, timeout=args.http_timeout)
        b.http_status = status
        b.final_url = final_url
        b.homepage_title = title
        b.homepage_email = email_addr
        b.hijack_signal = detect_domain_hijack(b)
        fetch_count += 1
        if args.verbose:
            print(f"[{fetch_count}/{min(len(to_fetch), args.max_http)}] {b.name}: {status} {title[:60]}", file=sys.stderr)
        time.sleep(args.delay)

    for b in businesses:
        if not b.domain:
            b.domain = domain_of(b.website)
        if not b.dns_ok and b.domain:
            b.dns_ok = dns_check(b.domain)
        b.lead_score, b.lead_angle = score_business(b, args.target)


def write_csv(path: str, businesses: list[Business]) -> None:
    fields = [
        "lead_score", "name", "category_key", "category_value", "lead_angle",
        "distance_m", "address", "phone", "email", "homepage_email", "website",
        "domain", "dns_ok", "hijack_signal", "http_status", "final_url", "homepage_title",
        "lat", "lon", "osm_type", "osm_id", "tags_json",
    ]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for b in businesses:
            row = dataclasses.asdict(b)
            w.writerow({k: row.get(k, "") for k in fields})


def md_escape(s: str) -> str:
    return clean_ws(s).replace("|", "\\|")


def write_markdown(path: str, businesses: list[Business], args: argparse.Namespace, query_text: str) -> None:
    now = dt.datetime.now().isoformat(timespec="seconds")
    top = sorted(businesses, key=lambda b: (-b.lead_score, b.distance_m or 10**9))[: args.summary_top]
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# Geoping Local Business Scan\n\n")
        f.write(f"Generated: `{now}`\n\n")
        f.write(f"Origin: `{args.lat}, {args.lon}`  \n")
        f.write(f"Radius: `{args.radius_m} m`  \n")
        f.write(f"Preset: `{args.preset}`  \n")
        f.write(f"Target: `{args.target}`  \n")
        f.write(f"Total candidates: `{len(businesses)}`\n\n")
        hijacked = [b for b in businesses if b.hijack_signal]
        if hijacked:
            f.write(f"**Hijacked domains detected: {len(hijacked)}** — see `hijack_signal` column in CSV.\n\n")
        f.write("## Top candidates\n\n")
        f.write("| score | name | category | distance | phone | website | hijack | angle |\n")
        f.write("|---:|---|---|---:|---|---|---|---|\n")
        for b in top:
            website = b.website or ""
            if website:
                website_cell = f"[{md_escape(b.domain or website)}]({website})"
            else:
                website_cell = ""
            hijack_cell = f"**{md_escape(b.hijack_signal)}**" if b.hijack_signal else ""
            f.write(
                f"| {b.lead_score} | {md_escape(b.name)} | {md_escape(b.category_key + ':' + b.category_value)} | "
                f"{b.distance_m or ''} | {md_escape(b.phone)} | {website_cell} | {hijack_cell} | {md_escape(b.lead_angle)} |\n"
            )
        f.write("\n## Suggested first offer copy\n\n")
        f.write("> I’m local and I’m testing a small research service: I turn messy local business data into a cleaned ranked prospect sheet / contactability audit. I made a tiny sample around your area. Would a 75–100 row ranked CSV plus a one-page outreach plan be useful?\n\n")
        f.write("## Run settings\n\n")
        f.write("```text\n")
        f.write(" ".join(sys.argv) + "\n")
        f.write("```\n\n")
        f.write("## Overpass query\n\n")
        f.write("```overpassql\n")
        f.write(query_text + "\n")
        f.write("```\n")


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


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Geofence + lightly ping local businesses; output ranked CSV/Markdown.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=EPILOG,
    )
    p.add_argument("--lat", type=float, required=True, help="Origin latitude (decimal degrees)")
    p.add_argument("--lon", type=float, required=True, help="Origin longitude (decimal degrees)")
    p.add_argument("--radius-m", type=int, default=8000, help="Search radius in meters (100–50000, default: 8000)")
    p.add_argument("--preset", choices=sorted(PRESET_QUERIES), default="b2b", help="Business category preset (default: b2b)")
    p.add_argument("--target", choices=["leads", "doc_rescue", "web_audit", "career_scan"], default="leads", help="Lead scoring angle (default: leads)")
    p.add_argument("--limit", type=int, default=500, help="Max Overpass elements to return (default: 500)")
    p.add_argument("--max-http", type=int, default=80, help="Max homepages to HTTP-check (default: 80)")
    p.add_argument("--delay", type=float, default=1.0, help="Seconds between homepage checks (default: 1.0)")
    p.add_argument("--http-timeout", type=int, default=8, help="Homepage fetch timeout in seconds (default: 8)")
    p.add_argument("--overpass-timeout", type=int, default=100, help="Overpass request timeout in seconds (default: 100)")
    p.add_argument("--no-http", action="store_true", help="Skip all HTTP fetches; DNS-check only")
    p.add_argument("--dns-only", action="store_true", help="DNS-check each domain only; skip HTTP fetches (faster)")
    p.add_argument("--filter-res", action="store_true", help="Drop residential apartment/leasing-office entries before scoring")
    p.add_argument("--summary-top", type=int, default=40, help="Rows in Markdown top-candidate table (default: 40)")
    p.add_argument("--out-prefix", default="geoping_scan", help="Output filename prefix (default: geoping_scan)")
    p.add_argument("--verbose", action="store_true", help="Print progress to stderr")
    args = p.parse_args(argv)

    if args.radius_m < 100 or args.radius_m > 50000:
        p.error("--radius-m should be between 100 and 50000")
    if args.max_http < 0:
        p.error("--max-http must be >= 0")

    query = overpass_query(args.lat, args.lon, args.radius_m, args.preset, args.limit)
    if args.verbose:
        print("Querying Overpass...", file=sys.stderr)
    payload = post_overpass(query, timeout=args.overpass_timeout)
    businesses = parse_businesses(payload, args.lat, args.lon)
    businesses.sort(key=lambda b: (b.distance_m if b.distance_m is not None else 10**9, b.name.lower()))

    if args.verbose:
        print(f"Found {len(businesses)} unique named candidates.", file=sys.stderr)

    if args.filter_res:
        before = len(businesses)
        businesses = [b for b in businesses if not is_residential_leasing(b)]
        if args.verbose:
            print(f"--filter-res: dropped {before - len(businesses)} residential/leasing entries, {len(businesses)} remain.", file=sys.stderr)

    enrich(businesses, args)
    businesses.sort(key=lambda b: (-b.lead_score, b.distance_m if b.distance_m is not None else 10**9, b.name.lower()))

    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = f"{args.out_prefix}_{args.preset}_{args.target}_{stamp}.csv"
    md_path = f"{args.out_prefix}_{args.preset}_{args.target}_{stamp}.md"
    write_csv(csv_path, businesses)
    write_markdown(md_path, businesses, args, query)

    print(json.dumps({
        "ok": True,
        "candidates": len(businesses),
        "csv": os.path.abspath(csv_path),
        "markdown": os.path.abspath(md_path),
        "top_10": [
            {
                "score": b.lead_score,
                "name": b.name,
                "category": f"{b.category_key}:{b.category_value}",
                "distance_m": b.distance_m,
                "website": b.website,
                "phone": b.phone,
                "angle": b.lead_angle,
            }
            for b in businesses[:10]
        ],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

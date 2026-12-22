"""Residential filtering, domain hijack detection, and lead scoring for geoping."""

from __future__ import annotations

import re

from geoping.config import HIJACK_RE, RESIDENTIAL_NAME_RE, Business

B2B_TERMS = (
    "office",
    "company",
    "construction",
    "engineer",
    "architect",
    "accountant",
    "lawyer",
    "craft",
    "plumber",
    "electrician",
    "hvac",
    "carpenter",
    "computer",
    "copyshop",
    "hardware",
    "trade",
    "industrial",
    "works",
    "car_repair",
    "clinic",
    "veterinary",
)


def is_residential_leasing(b: Business) -> bool:
    """True if this OSM entry looks like a residential apartment/leasing office."""
    name_lc = b.name.lower()
    if b.category_key == "office" and b.category_value in {"residential", "apartment"}:
        return True
    if RESIDENTIAL_NAME_RE.search(b.name):
        return True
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
    match = HIJACK_RE.search(title)
    if not match:
        return ""
    matched = match.group(0).strip()[:40]
    name_words = set(re.findall(r"[a-z]{4,}", b.name.lower()))
    title_words = set(re.findall(r"[a-z]{4,}", title.lower()))
    if name_words & title_words:
        return ""
    return matched


def score_business(b: Business, target: str) -> tuple[int, str]:
    """Compute deterministic lead score and human-readable outreach angles."""
    score = 0
    angles: list[str] = []

    if b.hijack_signal:
        score += 35
        angles.append(f"DOMAIN HIJACKED: '{b.hijack_signal}'")

    if b.phone:
        score += 10
    if b.email or b.homepage_email:
        score += 12
    if b.website:
        score += 8
    else:
        score += 18
        angles.append("no visible website in map data")

    cat = f"{b.category_key}:{b.category_value}".lower()
    if any(term in cat for term in B2B_TERMS):
        score += 20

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
    if any(sig in title for sig in ("coming soon", "under construction", "403 forbidden", "index of")):
        score += 20
        angles.append("weak homepage signal")

    t = target.lower()
    if t == "leads":
        if b.phone or b.email or b.homepage_email:
            score += 10
        if b.distance_m is not None and b.distance_m < 8000:
            score += 4
    elif t == "doc_rescue":
        if any(
            x in cat for x in ("craft", "industrial", "works", "computer", "copyshop", "hardware", "clinic")
        ):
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

    if b.distance_m is not None:
        score += max(0, 10 - int(b.distance_m / 2000))

    return score, "; ".join(angles[:3])

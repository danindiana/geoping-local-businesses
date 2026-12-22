"""Overpass API query construction, resilient HTTP POST, and OSM element parsing."""

from __future__ import annotations

import json
import math
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from geoping.config import (
    EMAIL_KEYS,
    OVERPASS_URL,
    PHONE_KEYS,
    PRESET_QUERIES,
    USER_AGENT,
    WEBSITE_KEYS,
    Business,
    address_from_tags,
    clean_ws,
    haversine_m,
    normalize_website,
    pick,
    primary_category,
)

RETRYABLE_HTTP_CODES = {429, 502, 503, 504}


def overpass_query(lat: float, lon: float, radius_m: int, preset: str, limit: int) -> str:
    """Build a validated Overpass QL around-query for the given origin, radius, preset, and limit."""
    if not (math.isfinite(lat) and -90.0 <= lat <= 90.0):
        raise ValueError(f"Invalid latitude: {lat!r}")
    if not (math.isfinite(lon) and -180.0 <= lon <= 180.0):
        raise ValueError(f"Invalid longitude: {lon!r}")
    if isinstance(radius_m, bool) or int(radius_m) <= 0:
        raise ValueError(f"radius_m must be positive, got {radius_m!r}")
    if isinstance(limit, bool) or int(limit) <= 0:
        raise ValueError(f"limit must be positive, got {limit!r}")
    if preset not in PRESET_QUERIES:
        raise ValueError(f"Unknown preset: {preset!r}")

    filters = PRESET_QUERIES[preset]
    body: list[str] = []
    for flt in filters:
        for kind in ("node", "way", "relation"):
            body.append(f"  {kind}(around:{int(radius_m)},{lat:.6f},{lon:.6f}){flt};")
    return "\n".join(
        [
            "[out:json][timeout:80];",
            "(",
            *body,
            ");",
            f"out center tags qt {int(limit)};",
        ]
    )


def post_overpass(
    query: str,
    timeout: int,
    *,
    retries: int = 2,
    backoff_seconds: float = 2.0,
) -> dict[str, Any]:
    """POST an Overpass QL query with verified TLS and bounded retry on transient errors."""
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")
    req = urllib.request.Request(
        OVERPASS_URL,
        data=data,
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    ctx = ssl.create_default_context()

    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                raw = resp.read()
            return json.loads(raw.decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code in RETRYABLE_HTTP_CODES and attempt < retries:
                time.sleep(backoff_seconds * (2**attempt))
                continue
            raise
        except (urllib.error.URLError, socket.timeout, TimeoutError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(backoff_seconds * (2**attempt))
                continue
            raise
    if last_exc is not None:
        raise last_exc
    return {"elements": []}


def element_latlon(el: dict[str, Any]) -> tuple[float | None, float | None]:
    """Extract (lat, lon) from an Overpass node or way/relation center."""
    if el.get("lat") is not None and el.get("lon") is not None:
        return float(el["lat"]), float(el["lon"])
    center = el.get("center") or {}
    if center.get("lat") is not None and center.get("lon") is not None:
        return float(center["lat"]), float(center["lon"])
    return None, None


def parse_businesses(payload: dict[str, Any], origin_lat: float, origin_lon: float) -> list[Business]:
    """Parse and deduplicate named Business entries from an Overpass JSON payload."""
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
        dist = (
            haversine_m(origin_lat, origin_lon, lat, lon)
            if lat is not None and lon is not None
            else None
        )
        out.append(
            Business(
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
            )
        )
    return out

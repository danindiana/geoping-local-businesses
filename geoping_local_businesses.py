#!/usr/bin/env python3
"""
geoping_local_businesses.py — Backwards-compatible CLI & re-export shim.

Core logic lives in the `geoping` package (`config`, `overpass`, `http_probe`,
`scoring`, `export`, `cli`). This module re-exports all public symbols and
remains directly executable as a CLI script.
"""

from __future__ import annotations

from geoping import (
    CSV_FIELDS,
    EMAIL_KEYS,
    EMAIL_RE,
    EPILOG,
    HIJACK_RE,
    OVERPASS_URL,
    PHONE_KEYS,
    PRESET_QUERIES,
    RESIDENTIAL_NAME_RE,
    USER_AGENT,
    WEBSITE_KEYS,
    Business,
    TitleParser,
    address_from_tags,
    build_parser,
    clean_ws,
    detect_domain_hijack,
    dns_check,
    domain_of,
    element_latlon,
    enrich,
    fetch_homepage,
    haversine_m,
    is_residential_leasing,
    main,
    md_escape,
    normalize_website,
    overpass_query,
    parse_businesses,
    pick,
    post_overpass,
    primary_category,
    sanitize_csv_cell,
    score_business,
    write_csv,
    write_markdown,
)

__all__ = [
    "CSV_FIELDS",
    "EMAIL_KEYS",
    "EMAIL_RE",
    "EPILOG",
    "HIJACK_RE",
    "OVERPASS_URL",
    "PHONE_KEYS",
    "PRESET_QUERIES",
    "RESIDENTIAL_NAME_RE",
    "USER_AGENT",
    "WEBSITE_KEYS",
    "Business",
    "TitleParser",
    "address_from_tags",
    "build_parser",
    "clean_ws",
    "detect_domain_hijack",
    "dns_check",
    "domain_of",
    "element_latlon",
    "enrich",
    "fetch_homepage",
    "haversine_m",
    "is_residential_leasing",
    "main",
    "md_escape",
    "normalize_website",
    "overpass_query",
    "parse_businesses",
    "pick",
    "post_overpass",
    "primary_category",
    "sanitize_csv_cell",
    "score_business",
    "write_csv",
    "write_markdown",
]

if __name__ == "__main__":
    raise SystemExit(main())

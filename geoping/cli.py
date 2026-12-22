"""CLI argument parser and entrypoint for geoping."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import sys

from geoping.config import EPILOG, PRESET_QUERIES
from geoping.export import write_csv, write_markdown
from geoping.http_probe import enrich
from geoping.overpass import overpass_query, parse_businesses, post_overpass
from geoping.scoring import is_residential_leasing


def build_parser() -> argparse.ArgumentParser:
    """Create the geoping CLI ArgumentParser."""
    p = argparse.ArgumentParser(
        description="Geofence + lightly ping local businesses; output ranked CSV/Markdown.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=EPILOG,
    )
    p.add_argument("--lat", type=float, required=True, help="Origin latitude (decimal degrees)")
    p.add_argument("--lon", type=float, required=True, help="Origin longitude (decimal degrees)")
    p.add_argument(
        "--radius-m",
        type=int,
        default=8000,
        help="Search radius in meters (100–50000, default: 8000)",
    )
    p.add_argument(
        "--preset",
        choices=sorted(PRESET_QUERIES),
        default="b2b",
        help="Business category preset (default: b2b)",
    )
    p.add_argument(
        "--target",
        choices=["leads", "doc_rescue", "web_audit", "career_scan"],
        default="leads",
        help="Lead scoring angle (default: leads)",
    )
    p.add_argument("--limit", type=int, default=500, help="Max Overpass elements to return (default: 500)")
    p.add_argument("--max-http", type=int, default=80, help="Max homepages to HTTP-check (default: 80)")
    p.add_argument("--delay", type=float, default=1.0, help="Seconds between homepage checks (default: 1.0)")
    p.add_argument("--http-timeout", type=int, default=8, help="Homepage fetch timeout in seconds (default: 8)")
    p.add_argument(
        "--overpass-timeout",
        type=int,
        default=100,
        help="Overpass request timeout in seconds (default: 100)",
    )
    p.add_argument("--no-http", action="store_true", help="Skip all HTTP fetches; DNS-check only")
    p.add_argument(
        "--dns-only",
        action="store_true",
        help="DNS-check each domain only; skip HTTP fetches (faster)",
    )
    p.add_argument(
        "--filter-res",
        action="store_true",
        help="Drop residential apartment/leasing-office entries before scoring",
    )
    p.add_argument(
        "--summary-top",
        type=int,
        default=40,
        help="Rows in Markdown top-candidate table (default: 40)",
    )
    p.add_argument("--out-prefix", default="geoping_scan", help="Output filename prefix (default: geoping_scan)")
    p.add_argument("--verbose", action="store_true", help="Print progress to stderr")
    return p


def main(argv: list[str] | None = None) -> int:
    """Run the geoping CLI workflow and return process exit status."""
    p = build_parser()
    args = p.parse_args(argv)

    if not (math.isfinite(args.lat) and -90.0 <= args.lat <= 90.0):
        p.error("--lat must be between -90 and 90")
    if not (math.isfinite(args.lon) and -180.0 <= args.lon <= 180.0):
        p.error("--lon must be between -180 and 180")
    if args.radius_m < 100 or args.radius_m > 50000:
        p.error("--radius-m should be between 100 and 50000")
    if args.limit < 1:
        p.error("--limit must be >= 1")
    if args.max_http < 0:
        p.error("--max-http must be >= 0")
    if not math.isfinite(args.delay) or args.delay < 0:
        p.error("--delay must be finite and >= 0")
    if args.http_timeout < 1:
        p.error("--http-timeout must be >= 1")
    if args.overpass_timeout < 1:
        p.error("--overpass-timeout must be >= 1")
    if args.summary_top < 0:
        p.error("--summary-top must be >= 0")

    query = overpass_query(args.lat, args.lon, args.radius_m, args.preset, args.limit)
    if args.verbose:
        print("Querying Overpass...", file=sys.stderr)
    try:
        payload = post_overpass(query, timeout=args.overpass_timeout)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"Overpass query failed: {exc}"}), file=sys.stderr)
        return 1

    businesses = parse_businesses(payload, args.lat, args.lon)
    businesses.sort(
        key=lambda b: (b.distance_m if b.distance_m is not None else 10**9, b.name.lower())
    )

    if args.verbose:
        print(f"Found {len(businesses)} unique named candidates.", file=sys.stderr)

    if args.filter_res:
        before = len(businesses)
        businesses = [b for b in businesses if not is_residential_leasing(b)]
        if args.verbose:
            print(
                f"--filter-res: dropped {before - len(businesses)} residential/leasing entries, {len(businesses)} remain.",
                file=sys.stderr,
            )

    enrich(businesses, args)
    businesses.sort(
        key=lambda b: (-b.lead_score, b.distance_m if b.distance_m is not None else 10**9, b.name.lower())
    )

    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = f"{args.out_prefix}_{args.preset}_{args.target}_{stamp}.csv"
    md_path = f"{args.out_prefix}_{args.preset}_{args.target}_{stamp}.md"
    write_csv(csv_path, businesses)
    write_markdown(md_path, businesses, args, query)

    print(
        json.dumps(
            {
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
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0

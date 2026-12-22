"""CSV and Markdown export with spreadsheet formula-injection neutralization."""

from __future__ import annotations

import argparse
import csv
import dataclasses
import datetime as dt
import re
import sys
from typing import Any

from geoping.config import Business, clean_ws

CSV_FIELDS = (
    "lead_score",
    "name",
    "category_key",
    "category_value",
    "lead_angle",
    "distance_m",
    "address",
    "phone",
    "email",
    "homepage_email",
    "website",
    "domain",
    "dns_ok",
    "hijack_signal",
    "http_status",
    "final_url",
    "homepage_title",
    "lat",
    "lon",
    "osm_type",
    "osm_id",
    "tags_json",
)

_SAFE_PHONE_RE = re.compile(r"^\+[\d\s().-]+$")
_SAFE_NUMBER_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")


def sanitize_csv_cell(value: Any) -> Any:
    """Neutralize leading spreadsheet formula triggers while preserving numbers and phone numbers."""
    if value is None or isinstance(value, (int, float, bool)):
        return value
    text = str(value)
    if not text:
        return text
    if text[0] in ("\t", "\r", "\n"):
        return "'" + text
    stripped = text.lstrip(" \t\r\n")
    if not stripped:
        return text
    first = stripped[0]
    if first in ("=", "@"):
        return "'" + text
    if first in ("+", "-"):
        if _SAFE_PHONE_RE.match(text) or _SAFE_NUMBER_RE.match(text):
            return text
        return "'" + text
    return text


def write_csv(path: str, businesses: list[Business]) -> None:
    """Write ranked businesses to a formula-safe UTF-8 CSV file."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(CSV_FIELDS))
        writer.writeheader()
        for b in businesses:
            row = dataclasses.asdict(b)
            writer.writerow({k: sanitize_csv_cell(row.get(k, "")) for k in CSV_FIELDS})


def md_escape(s: str) -> str:
    """Escape pipes and brackets for safe Markdown table rendering."""
    return clean_ws(s).replace("|", "\\|").replace("[", "\\[").replace("]", "\\]")


def _md_url_escape(url: str) -> str:
    """Escape characters that can break or inject out of a Markdown link destination."""
    return clean_ws(url).replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def write_markdown(
    path: str,
    businesses: list[Business],
    args: argparse.Namespace,
    query_text: str,
) -> None:
    """Write a Markdown summary report of the top candidates."""
    now = dt.datetime.now(tz=dt.timezone.utc).isoformat(timespec="seconds")
    top = sorted(
        businesses,
        key=lambda b: (-b.lead_score, b.distance_m if b.distance_m is not None else 10**9),
    )[: args.summary_top]
    with open(path, "w", encoding="utf-8") as f:
        f.write("# Geoping Local Business Scan\n\n")
        f.write(f"Generated: `{now}`\n\n")
        f.write(f"Origin: `{args.lat}, {args.lon}`  \n")
        f.write(f"Radius: `{args.radius_m} m`  \n")
        f.write(f"Preset: `{args.preset}`  \n")
        f.write(f"Target: `{args.target}`  \n")
        f.write(f"Total candidates: `{len(businesses)}`\n\n")
        hijacked = [b for b in businesses if b.hijack_signal]
        if hijacked:
            f.write(
                f"**Hijacked domains detected: {len(hijacked)}** — see `hijack_signal` column in CSV.\n\n"
            )
        f.write("## Top candidates\n\n")
        f.write("| score | name | category | distance | phone | website | hijack | angle |\n")
        f.write("|---:|---|---|---:|---|---|---|---|\n")
        for b in top:
            website = b.website or ""
            if website:
                website_cell = f"[{md_escape(b.domain or website)}]({_md_url_escape(website)})"
            else:
                website_cell = ""
            hijack_cell = f"**{md_escape(b.hijack_signal)}**" if b.hijack_signal else ""
            dist_cell = "" if b.distance_m is None else str(b.distance_m)
            f.write(
                f"| {b.lead_score} | {md_escape(b.name)} | {md_escape(b.category_key + ':' + b.category_value)} | "
                f"{dist_cell} | {md_escape(b.phone)} | {website_cell} | {hijack_cell} | {md_escape(b.lead_angle)} |\n"
            )
        f.write("\n## Suggested first offer copy\n\n")
        f.write(
            "> I’m local and I’m testing a small research service: I turn messy local business data into a cleaned ranked prospect sheet / contactability audit. I made a tiny sample around your area. Would a 75–100 row ranked CSV plus a one-page outreach plan be useful?\n\n"
        )
        f.write("## Run settings\n\n")
        f.write("```text\n")
        f.write(" ".join(sys.argv) + "\n")
        f.write("```\n\n")
        f.write("## Overpass query\n\n")
        f.write("```overpassql\n")
        f.write(query_text + "\n")
        f.write("```\n")

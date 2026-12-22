"""Comprehensive offline pytest suite for geoping package and backwards-compatible shim."""

from __future__ import annotations

import argparse
import csv
import io
import json
import socket
import sys
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import geoping  # noqa: E402
import geoping_local_businesses as shim  # noqa: E402
from geoping import config, export, http_probe, overpass, scoring  # noqa: E402


# ── Backwards-compatibility shim ─────────────────────────────────────────────


def test_shim_reexports_all_public_symbols():
    for name in (
        "OVERPASS_URL",
        "PRESET_QUERIES",
        "Business",
        "TitleParser",
        "clean_ws",
        "normalize_website",
        "domain_of",
        "address_from_tags",
        "haversine_m",
        "overpass_query",
        "post_overpass",
        "parse_businesses",
        "fetch_homepage",
        "dns_check",
        "is_residential_leasing",
        "detect_domain_hijack",
        "score_business",
        "enrich",
        "write_csv",
        "write_markdown",
        "main",
    ):
        assert hasattr(shim, name)
        assert getattr(shim, name) is getattr(geoping, name)


# ── Config / normalization helpers ───────────────────────────────────────────


def test_normalize_website_and_scheme_safety():
    assert config.normalize_website("example.com") == "https://example.com/"
    assert config.normalize_website("//example.com/about#top") == "https://example.com/about"
    assert config.normalize_website("http://Shop.Example.com:8080/a?b=1") == "http://Shop.Example.com:8080/a?b=1"
    # Non-http(s) schemes must be rejected
    assert config.normalize_website("file:///etc/passwd") == ""
    assert config.normalize_website("ftp://files.example.com") == ""
    assert config.normalize_website("javascript:alert(1)") == ""
    assert config.normalize_website("") == ""


def test_domain_of_strips_www_and_port():
    assert config.domain_of("https://www.Example.com:8443/path") == "example.com"
    assert config.domain_of("http://sub.domain.org/") == "sub.domain.org"
    assert config.domain_of("") == ""


def test_address_from_tags_and_haversine():
    assert config.address_from_tags({"addr:full": " 100  Main St "}) == "100 Main St"
    assert (
        config.address_from_tags(
            {
                "addr:housenumber": "500",
                "addr:street": "Congress Ave",
                "addr:city": "Austin",
                "addr:state": "TX",
                "addr:postcode": "78701",
            }
        )
        == "500 Congress Ave, Austin, TX, 78701"
    )
    assert config.haversine_m(30.2672, -97.7431, 30.2672, -97.7431) == 0
    # Antipodal points should not raise math domain error
    assert config.haversine_m(0.0, 0.0, 0.0, 180.0) > 20_000_000


# ── Overpass query & parsing ─────────────────────────────────────────────────


def test_overpass_query_validates_inputs():
    q = overpass.overpass_query(30.2672, -97.7431, 5000, "trades", 100)
    assert "around:5000,30.267200,-97.743100" in q
    assert "out center tags qt 100;" in q

    with pytest.raises(ValueError):
        overpass.overpass_query(95.0, -97.0, 5000, "b2b", 100)
    with pytest.raises(ValueError):
        overpass.overpass_query(float("nan"), -97.0, 5000, "b2b", 100)
    with pytest.raises(ValueError):
        overpass.overpass_query(30.0, -97.0, 5000, "unknown_preset", 100)
    with pytest.raises(ValueError):
        overpass.overpass_query(30.0, -97.0, 0, "b2b", 100)


def test_post_overpass_retries_on_429_and_succeeds():
    err = urllib.error.HTTPError(config.OVERPASS_URL, 429, "Too Many Requests", {}, io.BytesIO(b""))
    ok_resp = MagicMock()
    ok_resp.__enter__.return_value = ok_resp
    ok_resp.read.return_value = json.dumps({"elements": [{"type": "node", "id": 1}]}).encode()

    with (
        patch("urllib.request.urlopen", side_effect=[err, ok_resp]) as mock_open,
        patch("time.sleep"),
    ):
        payload = overpass.post_overpass("[out:json];out;", timeout=10, retries=2, backoff_seconds=0.01)
    assert len(payload["elements"]) == 1
    assert mock_open.call_count == 2


def test_parse_businesses_deduplicates_and_uses_center():
    payload = {
        "elements": [
            {"type": "node", "id": 1, "lat": 30.2672, "lon": -97.7431, "tags": {"name": "UnnamedSkip"}},
            {"type": "node", "id": 2, "lat": 30.2672, "lon": -97.7431, "tags": {}},
            {
                "type": "way",
                "id": 3,
                "center": {"lat": 30.2672, "lon": -97.7431},
                "tags": {
                    "name": "Acme Plumbing",
                    "craft": "plumber",
                    "phone": "+1-512-555-0100",
                    "website": "acmeplumbing.example",
                },
            },
            # Exact duplicate signature should be dropped
            {
                "type": "node",
                "id": 4,
                "lat": 30.2672,
                "lon": -97.7431,
                "tags": {
                    "name": "Acme Plumbing",
                    "craft": "plumber",
                    "website": "https://acmeplumbing.example/",
                },
            },
        ]
    }
    items = overpass.parse_businesses(payload, 30.2672, -97.7431)
    assert len(items) == 2
    acme = [b for b in items if b.name == "Acme Plumbing"][0]
    assert acme.distance_m == 0
    assert acme.website == "https://acmeplumbing.example/"


# ── HTTP probing & DNS ───────────────────────────────────────────────────────


def test_fetch_homepage_html_title_and_email_filtering():
    html_body = (
        b"<html><head><title>  Acme &amp; Sons  </title></head>"
        b"<body>foo@example.com real@acmeplumbing.org</body></html>"
    )
    resp = MagicMock()
    resp.__enter__.return_value = resp
    resp.status = 200
    resp.geturl.return_value = "https://acmeplumbing.org/"
    resp.headers = {"Content-Type": "text/html; charset=utf-8"}
    resp.read.return_value = html_body

    with (
        patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]),
        patch.object(http_probe, "_open_public_url", return_value=resp),
    ):
        status, final_url, title, email = http_probe.fetch_homepage("https://acmeplumbing.org/", timeout=5)
    assert status == "200"
    assert final_url == "https://acmeplumbing.org/"
    assert title == "Acme & Sons"
    assert email == "real@acmeplumbing.org"


def test_fetch_homepage_rejects_bad_scheme_and_handles_http_error():
    assert http_probe.fetch_homepage("file:///etc/passwd", timeout=5)[0] == "ERR:InvalidURL"

    err = urllib.error.HTTPError("https://dead.example/", 404, "Not Found", {}, io.BytesIO(b""))
    with (
        patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]),
        patch.object(http_probe, "_open_public_url", side_effect=err),
    ):
        status, _, _, _ = http_probe.fetch_homepage("https://dead.example/", timeout=5)
    assert status == "404"


def test_dns_check_does_not_mutate_global_socket_timeout():
    before = socket.getdefaulttimeout()
    with patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.2.3.4", 443))]):
        assert http_probe.dns_check("example.com", timeout=1.0) == "ok"
    assert socket.getdefaulttimeout() == before

    with patch("socket.getaddrinfo", side_effect=socket.gaierror("NXDOMAIN")):
        assert http_probe.dns_check("nx.invalid", timeout=1.0) == "fail"
    assert socket.getdefaulttimeout() == before


# ── Scoring, residential filter & hijack detection ───────────────────────────


def _make_biz(**overrides) -> config.Business:
    defaults = dict(
        osm_type="node",
        osm_id=1,
        name="Lone Star HVAC",
        lat=30.2672,
        lon=-97.7431,
        category_key="craft",
        category_value="hvac",
        address="100 Main St",
        phone="+1-512-555-0199",
        email="",
        website="https://lonestarhvac.example/",
        distance_m=1200,
        tags_json="{}",
    )
    defaults.update(overrides)
    return config.Business(**defaults)


def test_residential_filter():
    assert scoring.is_residential_leasing(_make_biz(name="Parkside Apartments", category_key="office", category_value="yes"))
    assert scoring.is_residential_leasing(_make_biz(name="Oakwood", category_key="office", category_value="residential"))
    assert not scoring.is_residential_leasing(_make_biz(name="Lone Star HVAC"))


def test_detect_domain_hijack():
    hijacked = _make_biz(http_status="200", homepage_title="Bandar Slot Online Terpercaya")
    assert scoring.detect_domain_hijack(hijacked) != ""

    legit_casino = _make_biz(name="Grand Casino", http_status="200", homepage_title="Grand Casino Austin")
    assert scoring.detect_domain_hijack(legit_casino) == ""

    not_200 = _make_biz(http_status="403", homepage_title="Slot Casino")
    assert scoring.detect_domain_hijack(not_200) == ""


def test_score_business_targets_and_hijack_boost():
    b_hijack = _make_biz(http_status="200", hijack_signal="slot")
    score_h, angle_h = scoring.score_business(b_hijack, "leads")
    b_normal = _make_biz(http_status="200", homepage_title="Lone Star HVAC")
    score_n, _ = scoring.score_business(b_normal, "leads")
    assert score_h > score_n + 30
    assert "DOMAIN HIJACKED" in angle_h

    _, angle_doc = scoring.score_business(_make_biz(), "doc_rescue")
    assert "documentation" in angle_doc


# ── CSV & Markdown export ────────────────────────────────────────────────────


def test_csv_formula_sanitization_and_markdown_export(tmp_path):
    b = _make_biz(
        name="=CMD|' /C calc'!A0",
        phone="+1-512-555-0199",
        distance_m=0,
        website="https://example.com/a(b)",
        domain="example.com",
        hijack_signal="parked by",
        lead_score=95,
        lead_angle="DOMAIN HIJACKED: 'parked by'",
    )
    csv_file = tmp_path / "out.csv"
    md_file = tmp_path / "out.md"
    export.write_csv(str(csv_file), [b])
    with csv_file.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["name"] == "'=CMD|' /C calc'!A0"
    assert rows[0]["phone"] == "+1-512-555-0199"
    assert rows[0]["lon"] == "-97.7431"

    args = argparse.Namespace(lat=30.2672, lon=-97.7431, radius_m=5000, preset="b2b", target="leads", summary_top=10)
    export.write_markdown(str(md_file), [b], args, "[out:json];out;")
    md = md_file.read_text(encoding="utf-8")
    assert "Hijacked domains detected: 1" in md
    assert "https://example.com/a%28b%29" in md
    # Distance 0 must render as "0", not empty string!
    assert "| 0 |" in md


# ── End-to-end CLI (fully mocked) ────────────────────────────────────────────


def test_cli_main_end_to_end_mocked(tmp_path, capsys):
    fake_payload = {
        "elements": [
            {
                "type": "node",
                "id": 101,
                "lat": 30.2672,
                "lon": -97.7431,
                "tags": {
                    "name": "Riverview Apartments",
                    "office": "residential",
                },
            },
            {
                "type": "node",
                "id": 102,
                "lat": 30.2700,
                "lon": -97.7400,
                "tags": {
                    "name": "Texas Plumbing Co",
                    "craft": "plumber",
                    "phone": "+1-512-555-0123",
                    "website": "texasplumbing.example",
                },
            },
        ]
    }
    prefix = str(tmp_path / "scan")
    with (
        patch("geoping.cli.post_overpass", return_value=fake_payload),
        patch("geoping.http_probe.dns_check", return_value="ok"),
    ):
        rc = geoping.main(
            [
                "--lat",
                "30.2672",
                "--lon",
                "-97.7431",
                "--radius-m",
                "5000",
                "--preset",
                "b2b",
                "--dns-only",
                "--filter-res",
                "--out-prefix",
                prefix,
            ]
        )
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["ok"] is True
    assert summary["candidates"] == 1
    assert Path(summary["csv"]).exists()
    assert Path(summary["markdown"]).exists()

"""Adversarial red-team tests for geoping (SSRF, CSV/Overpass injection, CLI errors, shim)."""

from __future__ import annotations

import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import geoping  # noqa: E402
import geoping_local_businesses as shim  # noqa: E402
from geoping import cli, export, http_probe, overpass  # noqa: E402


@pytest.mark.parametrize(
    "formula",
    [
        "=1+1",
        " =1+1",
        "   =SUM(A1:A5)",
        "\t+cmd|' /C calc'!A0",
        " \t=1+1",
        "\n=1+1",
        "\r=1+1",
        "  +cmd|' /C calc'!A0",
        "  -1+1",
        "  @SUM(1,2)",
        "+cmd|' /C calc'!A0",
        "-2+3",
    ],
)
def test_csv_formula_injection_blocked_with_leading_whitespace(formula: str) -> None:
    out = export.sanitize_csv_cell(formula)
    assert isinstance(out, str) and out.startswith("'"), f"Unneutralized: {formula!r} -> {out!r}"


def test_csv_preserves_legit_phone_and_negative_coords() -> None:
    assert export.sanitize_csv_cell("+1-512-555-0100") == "+1-512-555-0100"
    assert export.sanitize_csv_cell("-97.7431") == "-97.7431"
    assert export.sanitize_csv_cell(-97.7431) == -97.7431


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/",
        "http://127.0.0.1:8080/admin",
        "http://[::1]/",
        "http://[::1]:8080/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::ffff:127.0.0.1]/",
        "http://10.0.0.1/",
        "http://192.168.1.1/",
        "http://0.0.0.0/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://localhost/secret",
        "file:///etc/passwd",
    ],
)
def test_ssrf_bypasses_blocked_in_fetch_homepage(bad_url: str) -> None:
    with patch.object(http_probe, "_open_public_url") as mock_open:
        status, final_url, title, email = http_probe.fetch_homepage(bad_url, timeout=3)
    assert status in ("ERR:BlockedPrivateIP", "ERR:InvalidURL")
    assert (final_url, title, email) == ("", "", "")
    mock_open.assert_not_called()


def test_ssrf_dns_rebinding_and_redirect_to_loopback_blocked() -> None:
    fake_addrinfo = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]
    with (
        patch("socket.getaddrinfo", return_value=fake_addrinfo),
        patch.object(http_probe, "_open_public_url") as mock_open,
    ):
        status, *_ = http_probe.fetch_homepage("http://rebind.example.com/", timeout=3)
    assert status == "ERR:BlockedPrivateIP"
    mock_open.assert_not_called()

    handler = http_probe._SafeRedirectHandler()
    req = urllib.request.Request("https://public.example.com/")
    for target in (
        "http://127.0.0.1/secret",
        "http://[::1]/secret",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
    ):
        with pytest.raises(urllib.error.URLError):
            handler.redirect_request(req, None, 302, "Found", {}, target)


def test_overpass_injection_and_cli_error_exit_codes() -> None:
    for bad_preset in ('b2b"];out;//', "trades\n];out;", ".*"):
        with pytest.raises(ValueError, match="Unknown preset"):
            overpass.overpass_query(30.2672, -97.7431, 5000, bad_preset, 100)

    with pytest.raises(ValueError):
        overpass.overpass_query(30.2672, -97.7431, True, "b2b", 100)  # type: ignore[arg-type]

    # --delay nan rejected with exit code 2
    with pytest.raises(SystemExit) as exc:
        cli.main(["--lat", "30.2", "--lon", "-97.7", "--delay", "nan"])
    assert exc.value.code == 2

    # Overpass failure returns non-zero exit code 1
    with patch("geoping.cli.post_overpass", side_effect=RuntimeError("boom")):
        rc = cli.main(["--lat", "30.2", "--lon", "-97.7", "--no-http"])
    assert rc == 1


def test_shim_all_parity() -> None:
    assert set(shim.__all__) == set(geoping.__all__)
    for name in geoping.__all__:
        assert getattr(shim, name) is getattr(geoping, name)
